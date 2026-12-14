"""Pure runtime policy for the future v2 execution operation.

This module performs no Docker calls, starts no processes, and does not enable
execution. Image bindings come from trusted deployment configuration, never an
execution request. A digest makes a binding immutable; it does not establish the
image's provenance, contents, or suitability for untrusted code. Those remain
deployment acceptance requirements.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import os
from pathlib import PurePosixPath
import re
from types import MappingProxyType


CONTRACT_VERSION = "talentforge-execution-v2"
RUNTIME_POLICY_VERSION = "runtime-policy-v1"


class PolicyError(ValueError):
    """A policy failure with a safe code/message and no supplied configuration."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class ExecutionLimits:
    """Approved v2 ceilings; not candidate-controlled request options."""

    source_files: int = 100
    per_file_utf8_bytes: int = 100_000
    source_utf8_bytes: int = 1_000_000
    public_body_bytes: int = 2_000_000
    internal_body_bytes: int = 4_000_000
    tests: int = 50
    stdin_case_bytes: int = 16_384
    stdin_total_bytes: int = 262_144
    expected_output_case_bytes: int = 16_384
    stdout_case_bytes: int = 16_384
    stderr_case_bytes: int = 16_384
    captured_total_bytes: int = 262_144
    public_stdout_bytes: int = 65_536
    public_stderr_bytes: int = 65_536
    internal_response_bytes: int = 2_000_000
    default_run_seconds: int = 30
    max_run_seconds: int = 300
    max_concurrent_runs: int = 2
    max_workspaces: int = 20
    memory_limit_mb: int = 256
    cpus: float = 0.5
    pids_limit: int = 64
    workspace_tmpfs_mb: int = 64
    tmp_tmpfs_mb: int = 16
    keeper_uid: int = 65_533
    keeper_gid: int = 65_533
    candidate_uid: int = 65_534
    candidate_gid: int = 65_534


DEFAULT_LIMITS = ExecutionLimits()


@dataclass(frozen=True, slots=True)
class RuntimeSpec:
    identifier: str
    language: str
    extensions: tuple[str, ...]
    image_env: str
    executable: str
    fixed_args: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BoundRuntime:
    spec: RuntimeSpec
    image: str


_RUNTIMES = MappingProxyType({
    "python-3.12": RuntimeSpec(
        identifier="python-3.12",
        language="python",
        extensions=(".py",),
        image_env="EXECUTION_PYTHON_IMAGE",
        executable="/usr/local/bin/python",
        fixed_args=("-E", "-s", "-S", "-B", "-u"),
    ),
    "node-22": RuntimeSpec(
        identifier="node-22",
        language="javascript",
        extensions=(".js", ".mjs", ".cjs"),
        image_env="EXECUTION_NODE_IMAGE",
        executable="/usr/local/bin/node",
        fixed_args=("--no-addons",),
    ),
})

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}", flags=re.ASCII)
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", flags=re.ASCII)
_PORT = re.compile(r"[1-9][0-9]{0,4}", flags=re.ASCII)
_REPOSITORY_COMPONENT = re.compile(
    r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*", flags=re.ASCII
)


def get_runtime_spec(identifier: str) -> RuntimeSpec:
    """Return only an exact supported logical identifier, with no aliases."""
    if not isinstance(identifier, str) or identifier not in _RUNTIMES:
        raise PolicyError("unsupported_runtime", "Unsupported execution runtime")
    return _RUNTIMES[identifier]


def validate_entrypoint(runtime_spec: RuntimeSpec, path: str) -> None:
    """Check extension only; the contract validates path safety and membership.

    This helper intentionally does not normalize paths or verify that the source
    manifest contains the entrypoint. It must not be used as a path validator.
    """
    if not isinstance(path, str) or PurePosixPath(path).suffix not in runtime_spec.extensions:
        raise PolicyError(
            "unsupported_entrypoint", "Entrypoint extension does not match the execution runtime"
        )


def _invalid_image() -> PolicyError:
    return PolicyError(
        "runtime_image_invalid", "Trusted runtime image must be a fully qualified SHA-256 digest reference"
    )


def _validate_image(value: object) -> str:
    """Accept explicit registry/repository digest references, without tags.

    Registry DNS names, localhost, and host:port registries are supported. IPv6
    registry literals are intentionally not part of this initial policy.
    """
    if not isinstance(value, str) or value.count("@") != 1:
        raise _invalid_image()
    name, digest = value.split("@", 1)
    if len(name) > 255 or _DIGEST.fullmatch(digest) is None:
        raise _invalid_image()
    components = name.split("/")
    if len(components) < 2:
        raise _invalid_image()
    registry, repository = components[0], components[1:]
    if registry.count(":") > 1:
        raise _invalid_image()
    host, separator, port = registry.partition(":")
    if separator and (_PORT.fullmatch(port) is None or int(port) > 65_535):
        raise _invalid_image()
    if not ("." in host or host == "localhost" or separator):
        raise _invalid_image()
    if not all(_HOST_LABEL.fullmatch(label) for label in host.split(".")):
        raise _invalid_image()
    if not all(_REPOSITORY_COMPONENT.fullmatch(component) for component in repository):
        raise _invalid_image()
    return value


@dataclass(frozen=True, slots=True)
class RuntimePolicy:
    """Snapshot trusted bindings at construction and validate on resolution."""

    _bindings: Mapping[str, object]

    def __post_init__(self):
        object.__setattr__(self, "_bindings", MappingProxyType(dict(self._bindings)))

    @classmethod
    def from_environment(cls, mapping: Mapping[str, object] | None = None) -> "RuntimePolicy":
        environment = os.environ if mapping is None else mapping
        return cls({
            identifier: environment.get(spec.image_env)
            for identifier, spec in _RUNTIMES.items()
        })

    def resolve(self, identifier: str) -> BoundRuntime:
        spec = get_runtime_spec(identifier)
        image = self._bindings.get(identifier)
        if image is None or image == "":
            raise PolicyError("runtime_image_unconfigured", "Trusted runtime image is not configured")
        return BoundRuntime(spec=spec, image=_validate_image(image))
