"""Restricted Docker-backed execution worker.

The worker is inert unless an operator explicitly enables it for a remote,
mutually-authenticated Docker daemon after verifying the dedicated-host boundary.
Candidate programs are never launched as host processes.
"""

import base64
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tarfile
import threading
from typing import Protocol
from urllib.parse import urlparse
from uuid import UUID, uuid4
import time

from .contract_v2 import (
    CaseObservation,
    ContractError,
    ExecuteRequest,
    RunObservation,
)
from .runtime_policy import (
    DEFAULT_LIMITS,
    BoundRuntime,
    PolicyError,
    RuntimePolicy,
)

CONTAINER_LABEL = "talentforge.execution"
RUN_LABEL = "talentforge.execution.run"
CASE_LABEL = "talentforge.execution.case"
_REMOTE_DOCKER_HOST = re.compile(r"tcp://[^/\s:]+:[1-9][0-9]{0,4}\Z", re.ASCII)
_DNS_NAME = re.compile(
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)"
    r"(?:\.(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?))*\Z",
    re.ASCII,
)
_CONTAINER_ID = re.compile(r"[0-9a-f]{12,64}\Z", re.ASCII)


class WorkerError(RuntimeError):
    """Sanitized worker failure safe to translate at the HTTP boundary."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class _CaseCancelled(Exception):
    pass


class _CaseTimedOut(Exception):
    pass


@dataclass(frozen=True, slots=True)
class ExecutionGate:
    enabled: bool
    host: str | None = None
    tls_ca: str | None = None
    tls_cert: str | None = None
    tls_key: str | None = None
    runtimes: Mapping[str, BoundRuntime] | None = None

    @classmethod
    def from_environment(cls, environment=None, *, policy=None):
        env = os.environ if environment is None else environment
        if env.get("EXECUTION_ENABLED", "").lower() != "true":
            return cls(False)
        if env.get("EXECUTION_HOST_VERIFIED", "").lower() != "true":
            return cls(False)

        host = env.get("EXECUTION_DOCKER_HOST", "")
        parsed = urlparse(host)
        if (
            not _REMOTE_DOCKER_HOST.fullmatch(host)
            or parsed.scheme != "tcp"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
            or parsed.hostname is None
            or not _DNS_NAME.fullmatch(parsed.hostname)
        ):
            return cls(False)
        try:
            if parsed.port is None or parsed.port > 65_535:
                return cls(False)
        except ValueError:
            return cls(False)
        try:
            address = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            address = None
        if parsed.hostname.lower() == "localhost" or (address is not None and address.is_loopback):
            return cls(False)
        try:
            tls_dir = Path(env.get("EXECUTION_DOCKER_CERT_PATH", ""))
            tls_paths = tuple(tls_dir / name for name in ("ca.pem", "cert.pem", "key.pem"))
            if not all(path.is_file() for path in tls_paths):
                return cls(False)
        except (OSError, ValueError):
            return cls(False)

        runtime_policy = policy or RuntimePolicy.from_environment(env)
        try:
            runtimes = {
                "python-3.12": runtime_policy.resolve("python-3.12"),
                "node-22": runtime_policy.resolve("node-22"),
            }
        except PolicyError:
            return cls(False)
        return cls(True, host, *(str(path) for path in tls_paths), runtimes)


@dataclass(frozen=True, slots=True)
class ProcessResult:
    status: str
    exit_code: int | None
    duration_ms: int
    stdout: bytes
    stderr: bytes
    stdout_truncated: bool = False
    stderr_truncated: bool = False


class RuntimeDriver(Protocol):
    def execute_case(
        self,
        request: ExecuteRequest,
        test_case_id: int,
        stdin: str,
        deadline: float,
        cancel_event: threading.Event,
    ) -> ProcessResult: ...

    def cancel(self, run_id: UUID) -> None: ...

    def cleanup_run(self, run_id: UUID) -> None: ...

    def recover(self) -> None: ...


class JobStore:
    """Private durable job metadata; candidate source and stdin are not stored."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.parent.chmod(0o700)
        with self.connect() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS execution_jobs (
                    run_id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    state TEXT NOT NULL,
                    cancellation_requested INTEGER NOT NULL DEFAULT 0,
                    cleanup_state TEXT NOT NULL,
                    outcome TEXT,
                    observation_json TEXT,
                    updated_at TEXT NOT NULL
                )"""
            )
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()

    def claim(self, request: ExecuteRequest):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM execution_jobs WHERE run_id = ?", (str(request.run_id),)
            ).fetchone()
            if existing is None:
                active = db.execute(
                    "SELECT count(*) FROM execution_jobs WHERE state IN ('queued','running','cancelling')"
                ).fetchone()[0]
                if active >= DEFAULT_LIMITS.max_concurrent_runs:
                    raise WorkerError("CAPACITY_REACHED", "Execution capacity is unavailable")
            db.execute(
                """INSERT OR IGNORE INTO execution_jobs
                   (run_id, workspace_id, fingerprint, state, cleanup_state, updated_at)
                   VALUES (?, ?, ?, 'queued', 'pending', ?)""",
                (str(request.run_id), str(request.workspace_id), request.fingerprint(), self._now()),
            )
            row = db.execute(
                "SELECT * FROM execution_jobs WHERE run_id = ?", (str(request.run_id),)
            ).fetchone()
            if row["fingerprint"] != request.fingerprint():
                raise ContractError("RUN_CONFLICT", "Run identity is already bound to another request")
            if row["state"] == "queued":
                db.execute(
                    "UPDATE execution_jobs SET state = 'running', updated_at = ? WHERE run_id = ?",
                    (self._now(), str(request.run_id)),
                )
                return "claimed", None
            if row["state"] == "finished" and row["observation_json"]:
                return "finished", RunObservation.model_validate_json(row["observation_json"])
            if row["state"] in {"running", "cancelling"}:
                raise ContractError("RUN_IN_PROGRESS", "Run is already in progress")
            raise ContractError("RUN_TERMINAL", "Run has already reached a terminal state")

    def finish(self, observation: RunObservation):
        with self.connect() as db:
            db.execute(
                """UPDATE execution_jobs SET state = ?, cleanup_state = ?,
                   outcome = ?, observation_json = ?, updated_at = ? WHERE run_id = ?""",
                (
                    "cancelled" if observation.outcome == "cancelled" else "finished",
                    observation.cleanup_state,
                    observation.outcome,
                    observation.model_dump_json(),
                    self._now(),
                    str(observation.run_id),
                ),
            )

    def fail(self, run_id: UUID, *, cleanup_state="blocked", cancelled=False):
        with self.connect() as db:
            db.execute(
                """UPDATE execution_jobs SET state = ?, cleanup_state = ?,
                   outcome = ?, updated_at = ? WHERE run_id = ?""",
                (
                    "cancelled" if cancelled else "failed",
                    cleanup_state,
                    "cancelled" if cancelled else "failed",
                    self._now(),
                    str(run_id),
                ),
            )

    def request_cancel(self, run_id: UUID, workspace_id: UUID):
        with self.connect() as db:
            cursor = db.execute(
                """UPDATE execution_jobs SET cancellation_requested = 1,
                   state = CASE WHEN state = 'running' THEN 'cancelling' ELSE state END,
                   updated_at = ? WHERE run_id = ? AND workspace_id = ?
                     AND state IN ('queued', 'running', 'cancelling')""",
                (self._now(), str(run_id), str(workspace_id)),
            )
            return cursor.rowcount == 1

    def cancellation_requested(self, run_id: UUID):
        with self.connect() as db:
            row = db.execute(
                "SELECT cancellation_requested FROM execution_jobs WHERE run_id = ?",
                (str(run_id),),
            ).fetchone()
        if row is None:
            raise WorkerError("JOB_STATE_UNAVAILABLE", "Execution job state is unavailable")
        return bool(row["cancellation_requested"])

    def active_runs(self, workspace_id: UUID):
        with self.connect() as db:
            rows = db.execute(
                """SELECT run_id FROM execution_jobs WHERE workspace_id = ?
                   AND state IN ('queued','running','cancelling')""",
                (str(workspace_id),),
            ).fetchall()
        return tuple(UUID(row["run_id"]) for row in rows)

    def recover_interrupted(self, driver: RuntimeDriver):
        with self.connect() as db:
            rows = db.execute(
                "SELECT run_id FROM execution_jobs WHERE state IN ('queued','running','cancelling')"
            ).fetchall()
        for row in rows:
            run_id = UUID(row["run_id"])
            driver.cleanup_run(run_id)
            self.fail(run_id, cleanup_state="complete", cancelled=True)


class DockerRuntimeDriver:
    """Docker CLI adapter bound to a verified remote TLS daemon."""

    def __init__(self, gate: ExecutionGate):
        if not gate.enabled or not gate.host or not gate.runtimes:
            raise WorkerError("EXECUTION_DISABLED", "Execution host is not verified")
        self.gate = gate
        self._active: dict[UUID, set[str]] = {}
        self._active_lock = threading.Lock()

    def _command(self, *args):
        return [
            "docker", "--host", self.gate.host, "--tlsverify",
            "--tlscacert", self.gate.tls_ca,
            "--tlscert", self.gate.tls_cert,
            "--tlskey", self.gate.tls_key,
            *args,
        ]

    def _run_cli(self, args, *, input_data=None, timeout=10):
        try:
            return subprocess.run(
                args,
                input=input_data,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime is unavailable") from None

    @staticmethod
    def _safe_container_name(run_id, test_case_id):
        return f"tf-exec-{run_id.hex}-{test_case_id}-{uuid4().hex[:12]}"

    @staticmethod
    def _source_archive(request):
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w") as tar:
            for source in request.files:
                data = source.content.encode("utf-8")
                item = tarfile.TarInfo(source.path)
                item.size = len(data)
                item.mode = 0o444
                item.uid = DEFAULT_LIMITS.candidate_uid
                item.gid = DEFAULT_LIMITS.candidate_gid
                item.mtime = 0
                tar.addfile(item, fileobj=io.BytesIO(data))
        archive.seek(0)
        return archive.getvalue()

    def _create(self, request, test_case_id, name, runtime):
        limits = DEFAULT_LIMITS
        spec = runtime.spec
        keeper_args = (
            ("-c", "import time; time.sleep(3600)")
            if spec.identifier == "python-3.12"
            else ("-e", "setInterval(()=>{},2147483647)")
        )
        command = self._command(
            "create",
            "--name", name,
            "--label", f"{CONTAINER_LABEL}=case",
            "--label", f"{RUN_LABEL}={request.run_id}",
            "--label", f"{CASE_LABEL}={test_case_id}",
            "--network", "none",
            "--read-only",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true",
            "--security-opt", "seccomp=default",
            "--ulimit", "core=0:0",
            "--ulimit", "nofile=64:64",
            "--user", f"{limits.candidate_uid}:{limits.candidate_gid}",
            "--memory", f"{limits.memory_limit_mb}m",
            "--memory-swap", f"{limits.memory_limit_mb}m",
            "--cpus", str(limits.cpus),
            "--pids-limit", str(limits.pids_limit),
            "--restart", "no",
            "--log-driver", "none",
            "--tmpfs", (
                f"/workspace:rw,nosuid,nodev,noexec,size={limits.workspace_tmpfs_mb}m,"
                f"mode=700,uid={limits.candidate_uid},gid={limits.candidate_gid}"
            ),
            "--tmpfs", (
                f"/tmp:rw,nosuid,nodev,noexec,size={limits.tmp_tmpfs_mb}m,"
                f"mode=700,uid={limits.candidate_uid},gid={limits.candidate_gid}"
            ),
            "--workdir", "/workspace",
            "--pull", "never",
            "--entrypoint", spec.executable,
            runtime.image,
            *keeper_args,
        )
        try:
            result = self._run_cli(command)
        except WorkerError:
            self._cleanup_named_after_create(name, request.run_id)
            raise
        if result.returncode:
            self._cleanup_named_after_create(name, request.run_id)
            raise WorkerError("CONTAINER_CREATE_FAILED", "Execution container could not be created")
        try:
            identifier = result.stdout.decode("ascii", "strict").strip()
        except UnicodeDecodeError:
            self._cleanup_named_after_create(name, request.run_id)
            raise WorkerError("CONTAINER_CREATE_FAILED", "Execution container could not be created") from None
        if not _CONTAINER_ID.fullmatch(identifier):
            self._cleanup_named_after_create(name, request.run_id)
            raise WorkerError("CONTAINER_CREATE_FAILED", "Execution container could not be created")
        return identifier

    def _inspect_owned(self, container_id, run_id):
        result = self._run_cli(self._command("inspect", container_id))
        if result.returncode:
            message = result.stderr.decode("utf-8", "replace").lower()
            if "no such object" in message or "no such container" in message:
                return None
            raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime is unavailable")
        try:
            item = json.loads(result.stdout)[0]
            labels = item["Config"]["Labels"] or {}
        except (ValueError, KeyError, IndexError, TypeError):
            raise WorkerError("CONTAINER_INSPECT_FAILED", "Execution container ownership is unknown") from None
        if labels.get(CONTAINER_LABEL) != "case" or labels.get(RUN_LABEL) != str(run_id):
            raise WorkerError("CONTAINER_OWNERSHIP_MISMATCH", "Execution container ownership check failed")
        return item

    def _cleanup_named_after_create(self, name, run_id):
        result = self._run_cli(
            self._command("ps", "-aq", "--filter", f"name=^/{name}$")
        )
        if result.returncode:
            raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime is unavailable")
        try:
            identifiers = result.stdout.decode("ascii", "strict").splitlines()
        except UnicodeDecodeError:
            raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime is unavailable") from None
        for identifier in identifiers:
            self._remove_owned(identifier, run_id)

    def _remove_owned(self, container_id, run_id):
        if not _CONTAINER_ID.fullmatch(container_id):
            raise WorkerError("CONTAINER_OWNERSHIP_MISMATCH", "Execution container ownership check failed")
        if self._inspect_owned(container_id, run_id) is None:
            return
        result = self._run_cli(self._command("rm", "-f", container_id))
        if result.returncode:
            raise WorkerError("CONTAINER_CLEANUP_FAILED", "Execution container cleanup failed")

    def _kill_owned(self, container_id, run_id):
        if self._inspect_owned(container_id, run_id) is None:
            return
        result = self._run_cli(self._command("kill", container_id), timeout=5)
        if result.returncode and self._inspect_owned(container_id, run_id) is not None:
            raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime is unavailable")

    @staticmethod
    def _drain(pipe, buffer, limit, overflow):
        while True:
            chunk = pipe.read(8192)
            if not chunk:
                return
            remaining = limit - len(buffer)
            if remaining > 0:
                buffer.extend(chunk[:remaining])
            if len(chunk) > remaining:
                overflow.set()

    def execute_case(self, request, test_case_id, stdin, deadline, cancel_event):
        runtime = self.gate.runtimes[request.runtime]
        name = self._safe_container_name(request.run_id, test_case_id)
        container_id = self._create(request, test_case_id, name, runtime)
        with self._active_lock:
            self._active.setdefault(request.run_id, set()).add(container_id)
        started = time.monotonic()
        status = "runtime_error"
        exit_code = None
        stdout, stderr = bytearray(), bytearray()
        out_limit = threading.Event()
        err_limit = threading.Event()
        exec_process = None
        try:
            if cancel_event.is_set():
                raise _CaseCancelled
            if time.monotonic() >= deadline:
                raise _CaseTimedOut
            archive = self._source_archive(request)
            if cancel_event.is_set():
                raise _CaseCancelled
            if time.monotonic() >= deadline:
                raise _CaseTimedOut
            staged = self._run_cli(
                self._command("cp", "-", f"{container_id}:/workspace"),
                input_data=archive,
                timeout=10,
            )
            if cancel_event.is_set():
                raise _CaseCancelled
            if staged.returncode:
                raise WorkerError("SOURCE_STAGE_FAILED", "Source files could not be staged")
            if time.monotonic() >= deadline:
                raise _CaseTimedOut
            started_container = self._run_cli(self._command("start", container_id))
            if cancel_event.is_set():
                raise _CaseCancelled
            if started_container.returncode:
                raise WorkerError("CONTAINER_START_FAILED", "Execution container could not be started")
            if time.monotonic() >= deadline:
                raise _CaseTimedOut
            command = self._command(
                "exec", "-i", "--user",
                f"{DEFAULT_LIMITS.candidate_uid}:{DEFAULT_LIMITS.candidate_gid}",
                "--workdir", "/workspace", container_id,
                runtime.spec.executable, *runtime.spec.fixed_args, request.entry_point,
            )
            try:
                exec_process = subprocess.Popen(
                    command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    shell=False,
                )
            except OSError:
                if cancel_event.is_set():
                    raise _CaseCancelled from None
                raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime is unavailable") from None
            readers = (
                threading.Thread(
                    target=self._drain,
                    args=(exec_process.stdout, stdout, DEFAULT_LIMITS.stdout_case_bytes, out_limit),
                    daemon=True,
                ),
                threading.Thread(
                    target=self._drain,
                    args=(exec_process.stderr, stderr, DEFAULT_LIMITS.stderr_case_bytes, err_limit),
                    daemon=True,
                ),
            )
            for reader in readers:
                reader.start()

            def write_input():
                try:
                    exec_process.stdin.write(stdin.encode("utf-8"))
                    exec_process.stdin.flush()
                except (BrokenPipeError, OSError):
                    pass
                finally:
                    try:
                        exec_process.stdin.close()
                    except OSError:
                        pass

            writer = threading.Thread(target=write_input, daemon=True)
            writer.start()
            while exec_process.poll() is None:
                if cancel_event.is_set():
                    status = "not_run"
                    self._kill_owned(container_id, request.run_id)
                    break
                if out_limit.is_set() or err_limit.is_set():
                    status = "output_limit"
                    self._kill_owned(container_id, request.run_id)
                    break
                if time.monotonic() >= deadline:
                    status = "timeout"
                    self._kill_owned(container_id, request.run_id)
                    break
                time.sleep(0.01)
            try:
                exit_code = exec_process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                exec_process.kill()
                try:
                    exec_process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime did not stop") from None
                exit_code = None
            for reader in readers:
                reader.join(timeout=2)
            writer.join(timeout=2)
            if status == "runtime_error" and not cancel_event.is_set():
                status = "exited" if exit_code == 0 else "runtime_error"
            elif cancel_event.is_set():
                status = "not_run"
        except _CaseCancelled:
            status = "not_run"
        except _CaseTimedOut:
            status = "timeout"
        except WorkerError:
            if not cancel_event.is_set():
                raise
            status = "not_run"
        finally:
            try:
                if exec_process is not None and exec_process.poll() is None:
                    exec_process.kill()
                    try:
                        exec_process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime did not stop") from None
            finally:
                try:
                    self._remove_owned(container_id, request.run_id)
                finally:
                    with self._active_lock:
                        active = self._active.get(request.run_id)
                        if active:
                            active.discard(container_id)
                            if not active:
                                self._active.pop(request.run_id, None)
        duration = min(max(int((time.monotonic() - started) * 1000), 0), 2_147_483_647)
        return ProcessResult(
            status, exit_code, duration, bytes(stdout), bytes(stderr),
            out_limit.is_set(), err_limit.is_set(),
        )

    def cancel(self, run_id):
        with self._active_lock:
            identifiers = tuple(self._active.get(run_id, ()))
        for identifier in identifiers:
            self._kill_owned(identifier, run_id)

    def cleanup_run(self, run_id):
        result = self._run_cli(
            self._command(
                "ps", "-aq", "--filter", f"label={CONTAINER_LABEL}=case",
                "--filter", f"label={RUN_LABEL}={run_id}",
            )
        )
        if result.returncode:
            raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime is unavailable")
        try:
            identifiers = result.stdout.decode("ascii", "strict").splitlines()
        except UnicodeDecodeError:
            raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime is unavailable") from None
        for identifier in identifiers:
            self._remove_owned(identifier, run_id)
        with self._active_lock:
            self._active.pop(run_id, None)

    def recover(self):
        result = self._run_cli(
            self._command("ps", "-aq", "--filter", f"label={CONTAINER_LABEL}=case")
        )
        if result.returncode:
            raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime is unavailable")
        try:
            identifiers = result.stdout.decode("ascii", "strict").splitlines()
        except UnicodeDecodeError:
            raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime is unavailable") from None
        for identifier in identifiers:
            if not _CONTAINER_ID.fullmatch(identifier):
                raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime returned an invalid container ID")
            inspected = self._run_cli(self._command("inspect", identifier))
            if inspected.returncode:
                message = inspected.stderr.decode("utf-8", "replace").lower()
                if "no such object" in message or "no such container" in message:
                    continue
                raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime is unavailable")
            try:
                labels = json.loads(inspected.stdout)[0]["Config"]["Labels"] or {}
            except (ValueError, KeyError, IndexError, TypeError):
                raise WorkerError("CONTAINER_INSPECT_FAILED", "Execution container ownership is unknown") from None
            if labels.get(CONTAINER_LABEL) != "case":
                continue
            try:
                run_id = UUID(labels[RUN_LABEL])
            except (ValueError, KeyError, TypeError):
                raise WorkerError("CONTAINER_INSPECT_FAILED", "Execution container ownership is unknown") from None
            self._remove_owned(identifier, run_id)


class ExecutionWorker:
    def __init__(self, store: JobStore, driver: RuntimeDriver):
        self.store = store
        self.driver = driver
        self._events: dict[UUID, threading.Event] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _case_observation(test_case_id, result):
        stdout = result.stdout[:DEFAULT_LIMITS.stdout_case_bytes]
        stderr = result.stderr[:DEFAULT_LIMITS.stderr_case_bytes]
        stdout_truncated = result.stdout_truncated or len(result.stdout) > len(stdout)
        stderr_truncated = result.stderr_truncated or len(result.stderr) > len(stderr)
        status = result.status
        if len(result.stdout) > len(stdout) or len(result.stderr) > len(stderr):
            status = "output_limit"
            stdout_truncated = stdout_truncated or len(result.stdout) > len(stdout)
            stderr_truncated = stderr_truncated or len(result.stderr) > len(stderr)
        if status == "not_run":
            return CaseObservation(
                test_case_id=test_case_id, process_status=status, exit_code=None, duration_ms=0,
            )
        return CaseObservation(
            test_case_id=test_case_id,
            process_status=status,
            exit_code=result.exit_code,
            duration_ms=result.duration_ms,
            stdout_base64=base64.b64encode(stdout).decode("ascii"),
            stderr_base64=base64.b64encode(stderr).decode("ascii"),
            stdout_truncated=stdout_truncated,
            stderr_truncated=stderr_truncated,
        )

    def execute(self, request: ExecuteRequest):
        claim, cached = self.store.claim(request)
        if claim == "finished":
            return cached
        cancel_event = threading.Event()
        with self._lock:
            self._events[request.run_id] = cancel_event
        cases = []
        captured_bytes = 0
        deadline = time.monotonic() + max(
            0.0, request.deadline_at.timestamp() - datetime.now(timezone.utc).timestamp()
        )
        outcome = "completed"
        cleanup_state = "complete"
        try:
            if self.store.cancellation_requested(request.run_id):
                cancel_event.set()
            for test in request.tests:
                if cancel_event.is_set():
                    outcome = "cancelled"
                    break
                case_deadline = min(deadline, time.monotonic() + test.timeout_seconds)
                if case_deadline <= time.monotonic():
                    result = ProcessResult("timeout", None, 0, b"", b"")
                else:
                    result = self.driver.execute_case(
                        request, test.test_case_id, test.stdin, case_deadline, cancel_event
                    )
                if (
                    len(result.stdout) > DEFAULT_LIMITS.stdout_case_bytes
                    or len(result.stderr) > DEFAULT_LIMITS.stderr_case_bytes
                ):
                    result = ProcessResult(
                        "output_limit",
                        result.exit_code,
                        result.duration_ms,
                        result.stdout,
                        result.stderr,
                        result.stdout_truncated
                        or len(result.stdout) > DEFAULT_LIMITS.stdout_case_bytes,
                        result.stderr_truncated
                        or len(result.stderr) > DEFAULT_LIMITS.stderr_case_bytes,
                    )
                raw_size = len(result.stdout) + len(result.stderr)
                remaining = max(0, DEFAULT_LIMITS.captured_total_bytes - captured_bytes)
                if raw_size > remaining:
                    limited_stdout = result.stdout[:remaining]
                    limited_stderr = result.stderr[:max(0, remaining - len(limited_stdout))]
                    result = ProcessResult(
                        "output_limit",
                        result.exit_code,
                        result.duration_ms,
                        limited_stdout,
                        limited_stderr,
                        result.stdout_truncated or len(limited_stdout) < len(result.stdout),
                        result.stderr_truncated or len(limited_stderr) < len(result.stderr),
                    )
                captured_bytes += len(result.stdout) + len(result.stderr)
                observation = self._case_observation(test.test_case_id, result)
                cases.append(observation)
                if cancel_event.is_set():
                    outcome = "cancelled"
                    break
                if result.status == "timeout":
                    outcome = "timeout"
                elif result.status != "exited" or result.exit_code != 0:
                    outcome = "failed"
                if result.status == "output_limit":
                    for remaining_test in request.tests[len(cases):]:
                        cases.append(CaseObservation(
                            test_case_id=remaining_test.test_case_id,
                            process_status="not_run",
                            exit_code=None,
                            duration_ms=0,
                        ))
                    break
            if cancel_event.is_set():
                outcome = "cancelled"
            self.driver.cleanup_run(request.run_id)
            with self._lock:
                if cancel_event.is_set():
                    outcome = "cancelled"
                observation = RunObservation(
                    contract_version=request.contract_version,
                    run_id=request.run_id,
                    workspace_id=request.workspace_id,
                    task_id=request.task_id,
                    source_snapshot_hash=request.source_snapshot_hash,
                    execution_state="finished",
                    cleanup_state=cleanup_state,
                    outcome=outcome,
                    case_observations=tuple(cases),
                )
                observation.validate_for(request)
                self.store.finish(observation)
            return observation
        except Exception:
            try:
                self.driver.cleanup_run(request.run_id)
                cleanup_state = "complete"
            except WorkerError:
                cleanup_state = "blocked"
            self.store.fail(request.run_id, cleanup_state=cleanup_state)
            raise
        finally:
            with self._lock:
                self._events.pop(request.run_id, None)

    def cancel(self, run_id: UUID, workspace_id: UUID):
        with self._lock:
            if not self.store.request_cancel(run_id, workspace_id):
                return False
            event = self._events.get(run_id)
            if event is not None:
                event.set()
        if event is not None:
            self.driver.cancel(run_id)
        return True

    def cancel_workspace(self, workspace_id: UUID):
        for run_id in self.store.active_runs(workspace_id):
            self.cancel(run_id, workspace_id)

    def recover(self):
        self.driver.recover()
        self.store.recover_interrupted(self.driver)


def create_worker(gate: ExecutionGate, database_path: str | Path):
    if not gate.enabled:
        return None
    return ExecutionWorker(JobStore(database_path), DockerRuntimeDriver(gate))
