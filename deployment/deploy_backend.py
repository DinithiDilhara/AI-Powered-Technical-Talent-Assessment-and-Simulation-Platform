"""Promote one reviewed backend digest and restore the previous digest on failure.

No migration, database mutation, execution-service rollout or volume deletion is
performed. The protected workflow supplies approvals; a local invocation defaults
to inspection only. Docker diagnostics and Compose secrets are never printed.
"""

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from dataclasses import dataclass


class DeploymentError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    image: str
    previous: str
    repository: str
    revision: str
    daemon_id: str
    project: str
    env_file: str
    apply: bool = False

    @classmethod
    def from_environment(cls):
        values = os.environ
        if values.get("MEMBER4_DEPLOY_ENABLED") != "true":
            raise DeploymentError("Application deployment has not been enabled by its owner")
        if values.get("MEMBER4_MIGRATION_APPROVED") != "true":
            raise DeploymentError("Migration compatibility, backup and rollback approval is required")
        if values.get("GITHUB_REF") not in {"refs/heads/main", "refs/heads/development"}:
            raise DeploymentError("Use an approved main or development revision")
        return cls(
            values.get("BACKEND_IMAGE", ""), values.get("PREVIOUS_BACKEND_IMAGE", ""),
            values.get("MEMBER4_BACKEND_REPOSITORY", ""), values.get("GITHUB_SHA", ""),
            values.get("MEMBER4_APPLICATION_DOCKER_ID", ""), values.get("MEMBER4_COMPOSE_PROJECT", ""),
            values.get("MEMBER4_PRODUCTION_ENV_FILE", ""), values.get("APPLY_DEPLOYMENT") == "true",
        )

    def validate(self):
        if sys.platform != "linux":
            raise DeploymentError("Use the separately approved Linux application runner")
        # Exact repository matching prevents substituting another registry/image.
        if not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)+(?:\:[1-9][0-9]{0,4})?/[a-z0-9]+(?:[._/-][a-z0-9]+)*", self.repository):
            raise DeploymentError("Configure a fully qualified approved backend repository")
        for image in (self.image, self.previous):
            if not re.fullmatch(re.escape(self.repository) + r"@sha256:[0-9a-f]{64}", image):
                raise DeploymentError("Both releases must be digests in the approved backend repository")
        if self.image == self.previous or not re.fullmatch(r"[0-9a-f]{40}", self.revision):
            raise DeploymentError("A distinct rollback digest and exact Git revision are required")
        if not self.daemon_id or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", self.project):
            raise DeploymentError("Record the application daemon identity and existing Compose project")
        path = Path(self.env_file)
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            raise DeploymentError("Preprovision an absolute regular production environment file")
        metadata = path.stat()
        if metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) & 0o077:
            raise DeploymentError("The production environment file must be runner-owned and owner-only")


class BackendDeployment:
    def __init__(self, settings):
        self.settings = settings
        self.root = Path(__file__).resolve().parents[1]

    def call(self, *arguments, image=None, timeout=30):
        environment = dict(os.environ, BACKEND_IMAGE=image or self.settings.image)
        # Select the local application daemon explicitly; never inherit a remote
        # execution context or Docker client TLS credentials.
        for key in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"):
            environment.pop(key, None)
        try:
            result = subprocess.run(
                ["docker", "--host", "unix:///var/run/docker.sock", *arguments],
                env=environment, capture_output=True, timeout=timeout, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise DeploymentError("Application Docker operation unavailable or timed out") from None
        if result.returncode:
            raise DeploymentError("Application Docker operation failed; consult protected host logs")
        return result.stdout

    def read(self, *arguments, **kwargs):
        try:
            return json.loads(self.call(*arguments, **kwargs))
        except (ValueError, UnicodeError):
            raise DeploymentError("Application Docker returned invalid metadata") from None

    def compose(self, *arguments, **kwargs):
        return self.call(
            "compose", "--project-name", self.settings.project, "--env-file", self.settings.env_file,
            "-f", str(self.root / "compose.production.yaml"),
            "-f", str(self.root / "compose.release.yaml"), *arguments, **kwargs,
        )

    def preflight(self):
        self.settings.validate()
        info = self.read("info", "--format", "{{json .}}")
        if (info.get("ID") != self.settings.daemon_id or info.get("OSType") != "linux"
                or "docker desktop" in str(info.get("OperatingSystem", "")).lower()
                or any("com.docker.desktop" in str(label) for label in info.get("Labels", []))):
            raise DeploymentError("This is not the independently approved Linux application daemon")
        try:
            config = json.loads(self.compose("config", "--format", "json"))
            backend = config["services"]["backend"]
            environment = backend.get("environment", {})
            if set(config["services"]) != {"backend"} or backend["image"] != self.settings.image:
                raise ValueError
            if (environment.get("EXECUTION_SERVICE_URL") or environment.get("EXECUTION_SERVICE_TOKEN")
                    or str(environment.get("EXECUTION_ENABLED", "false")).lower() != "false"):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise DeploymentError("Review the backend-only configuration; candidate execution must stay disabled") from None
        identifiers = self.compose("ps", "--all", "--quiet", "backend").decode().split()
        if len(identifiers) != 1 or not re.fullmatch(r"[0-9a-f]{12,64}", identifiers[0]):
            raise DeploymentError("Exactly one existing backend is required; bootstrap is separately approved")
        current = self.read("inspect", identifiers[0])[0]
        previous = self.read("image", "inspect", self.settings.previous)[0]
        if (not current.get("State", {}).get("Running") or current["Image"] != previous["Id"]
                or self.settings.previous not in previous.get("RepoDigests", [])):
            raise DeploymentError("The current running backend must match the preloaded rollback digest")

    def verify_image(self, image, *, revision=None):
        metadata = self.read("image", "inspect", image)[0]
        if (metadata.get("Os") != "linux" or image not in metadata.get("RepoDigests", [])
                or metadata.get("Config", {}).get("User") in (None, "", "0", "root", "0:0")
                or metadata.get("Config", {}).get("Volumes")):
            raise DeploymentError("Release image identity, non-root policy or filesystem policy failed")
        if revision and metadata.get("Config", {}).get("Labels", {}).get("org.opencontainers.image.revision") != revision:
            raise DeploymentError("Release image provenance does not match the verified CI revision")

    def rollout(self, image):
        self.compose("up", "-d", "--no-build", "--no-deps", "--wait", "--wait-timeout", "90", "backend", image=image, timeout=120)
        identifier = self.compose("ps", "--quiet", "backend", image=image).decode().strip()
        if not re.fullmatch(r"[0-9a-f]{12,64}", identifier):
            raise DeploymentError("Rollout did not produce exactly one backend container")
        actual = self.read("inspect", identifier)[0]
        expected = self.read("image", "inspect", image)[0]
        if actual.get("Image") != expected.get("Id") or not actual.get("State", {}).get("Running"):
            raise DeploymentError("Running backend does not match the requested digest")
        # Fixed loopback endpoints only. /db-test executes SELECT 1, never a migration.
        probe = (
            "import json,urllib.request\n"
            "opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))\n"
            "checks=[('/health','status','healthy'),('/db-test','message','Database connection successful!')]\n"
            "for path,key,value in checks:\n"
            "    with opener.open('http://127.0.0.1:8000'+path,timeout=5) as response:\n"
            "        if json.loads(response.read(4096)).get(key) != value:\n"
            "            raise RuntimeError('health failed')\n"
        )
        self.compose("exec", "-T", "backend", "python", "-c", probe, image=image, timeout=20)

    def run(self):
        self.preflight()
        if not self.settings.apply:
            return "Read-only application preflight passed; no release was pulled or deployed"
        for image in (self.settings.image, self.settings.previous):
            self.call("pull", image, timeout=180)
            self.verify_image(image, revision=self.settings.revision if image == self.settings.image else None)
        try:
            self.rollout(self.settings.image)
        except (DeploymentError, LookupError, TypeError, ValueError):
            try:
                self.rollout(self.settings.previous)
            except (DeploymentError, LookupError, TypeError, ValueError):
                raise DeploymentError("Rollout and rollback health checks failed; operator intervention required") from None
            raise DeploymentError("Rollout failed; previous digest restored and health verified") from None
        return "Backend digest promoted; application and database health checks passed; execution remains disabled"


def main():
    try:
        print(BackendDeployment(Settings.from_environment()).run())
    except DeploymentError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (KeyError, IndexError, TypeError):
        # Metadata/configuration errors never print command output or secrets.
        print("Deployment stopped. Review protected host diagnostics and approved rollback state.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
