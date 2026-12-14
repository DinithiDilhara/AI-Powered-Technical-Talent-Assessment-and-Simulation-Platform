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
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import subprocess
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
    decode_body,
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
_OUTPUT_PROTOCOL_VERSION = "talentforge-process-output-v1"
_OUTPUT_PROTOCOL_BYTES = 65_536
_CLI_DIAGNOSTIC_BYTES = 4_096
log = logging.getLogger(__name__)

# Fixed, trusted helper programs run only inside a fresh restricted container.
# PID 1 exits at an absolute deadline even when the controller or CLI disappears;
# Linux then terminates every process in that container's PID namespace.
_PYTHON_KEEPER = """import os,sys,time
deadline=float(sys.argv[1])
monotonic_deadline=time.monotonic()+max(0,min(float(sys.argv[2]),deadline-time.time()))
while True:
    remaining=min(deadline-time.time(),monotonic_deadline-time.monotonic())
    if remaining <= 0: os._exit(0)
    time.sleep(min(remaining,0.1))
"""
_NODE_KEEPER = """const deadline=Number(process.argv[1]);
const budget=Number(process.argv[2]);
if (!Number.isFinite(deadline)||!Number.isFinite(budget)) process.exit(1);
const duration=Math.max(0,Math.min(budget*1000,deadline*1000-Date.now()));
const monotonicDeadline=process.hrtime.bigint()+BigInt(Math.floor(duration*1e6));
function tick() {
  const remaining=Math.min(deadline*1000-Date.now(),Number(monotonicDeadline-process.hrtime.bigint())/1e6);
  if (remaining<=0) process.exit(0);
  setTimeout(tick,Math.min(remaining,100));
}
tick();
"""

# Staging happens after tmpfs is mounted and before any candidate process exists.
# The manifest is constructed from the already validated immutable request. These
# helpers recheck paths, reject symlinks, and create only exclusive regular files.
_PYTHON_STAGER = r"""import json,os,re,stat,sys
raw=sys.stdin.buffer.read(4000001)
if len(raw)>4000000: raise ValueError('manifest limit')
files=json.loads(raw)
if not isinstance(files,list) or not 1<=len(files)<=100: raise ValueError('manifest')
segment=re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]*\Z')
reserved=re.compile(r'(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|\Z)',re.I)
total=0
for item in files:
    if not isinstance(item,dict) or set(item)!={'path','content'}: raise ValueError('file')
    name,content=item['path'],item['content']
    if not isinstance(name,str) or not 1<=len(name)<=160 or not isinstance(content,str): raise ValueError('file')
    parts=name.split('/')
    if any(not segment.fullmatch(p) or p.endswith('.') or reserved.match(p) for p in parts): raise ValueError('path')
    data=content.encode('utf-8'); total+=len(data)
    if len(data)>100000 or total>1000000: raise ValueError('source limit')
    parent='/workspace'
    for part in parts[:-1]:
        parent+='/'+part
        try: os.mkdir(parent,0o700)
        except FileExistsError:
            if not stat.S_ISDIR(os.lstat(parent).st_mode): raise ValueError('directory')
    fd=os.open(parent+'/'+parts[-1],os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o444)
    with os.fdopen(fd,'wb') as target: target.write(data)
"""
_NODE_STAGER = r"""const fs=require('node:fs');
const raw=fs.readFileSync(0);
if(raw.length>4000000) throw Error('manifest limit');
const files=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(raw));
if(!Array.isArray(files)||files.length<1||files.length>100) throw Error('manifest');
const segment=/^[A-Za-z0-9_][A-Za-z0-9_.-]*$/;
const reserved=/^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i;
let total=0;
for(const item of files) {
  if(!item||Object.keys(item).sort().join(',')!=='content,path') throw Error('file');
  const name=item.path,content=item.content;
  if(typeof name!=='string'||name.length<1||name.length>160||typeof content!=='string') throw Error('file');
  const parts=name.split('/');
  if(parts.some(p=>!segment.test(p)||/[\r\n]/.test(p)||p.endsWith('.')||reserved.test(p))) throw Error('path');
  const data=Buffer.from(content,'utf8'); total+=data.length;
  if(data.length>100000||total>1000000) throw Error('source limit');
  let parent='/workspace';
  for(const part of parts.slice(0,-1)) {
    parent+='/'+part;
    try {fs.mkdirSync(parent,{mode:0o700});}
    catch(error) {if(error.code!=='EEXIST'||!fs.lstatSync(parent).isDirectory()) throw error;}
  }
  const fd=fs.openSync(parent+'/'+parts.at(-1),fs.constants.O_WRONLY|fs.constants.O_CREAT|fs.constants.O_EXCL|fs.constants.O_NOFOLLOW,0o444);
  try {fs.writeFileSync(fd,data);} finally {fs.closeSync(fd);}
}
"""

# These fixed in-container wrappers encode candidate streams separately from
# Docker CLI diagnostics. They are an OUTPUT FORMAT, not a trust boundary: a
# candidate sharing their UID may tamper with them or choose its own exit/output.
# IDs, elapsed time, deadlines, resource ceilings, grading and physical cleanup
# remain controller/backend responsibilities and are never accepted in this frame.
_PYTHON_OUTPUT_WRAPPER = r"""import base64,json,os,selectors,subprocess,sys,threading
data=sys.stdin.buffer.read(16385)
if len(data)>16384: raise ValueError('stdin limit')
child=subprocess.Popen(['/usr/local/bin/python','-E','-s','-S','-B','-u',sys.argv[1]],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,cwd='/workspace',shell=False)
def feed():
    try: child.stdin.write(data); child.stdin.flush()
    except (BrokenPipeError,OSError): pass
    finally:
        try: child.stdin.close()
        except OSError: pass
threading.Thread(target=feed,daemon=True).start()
streams=[bytearray(),bytearray()]; truncated=[False,False]
selector=selectors.DefaultSelector()
selector.register(child.stdout,selectors.EVENT_READ,0)
selector.register(child.stderr,selectors.EVENT_READ,1)
overflow=False
while selector.get_map() and not overflow:
    for key,_ in selector.select():
        chunk=os.read(key.fileobj.fileno(),8192)
        if not chunk: selector.unregister(key.fileobj); continue
        index=key.data; remaining=16384-len(streams[index])
        streams[index].extend(chunk[:remaining])
        if len(chunk)>remaining:
            truncated[index]=True; overflow=True
            if child.poll() is None: child.kill()
            break
selector.close()
if overflow:
    child.stdout.close(); child.stderr.close()
code=child.wait(timeout=2) if overflow else child.wait()
frame={'protocolVersion':'talentforge-process-output-v1','exitCode':code,'stdoutBase64':base64.b64encode(streams[0]).decode('ascii'),'stderrBase64':base64.b64encode(streams[1]).decode('ascii'),'stdoutTruncated':truncated[0],'stderrTruncated':truncated[1]}
sys.stdout.write(json.dumps(frame,separators=(',',':')))
"""
_NODE_OUTPUT_WRAPPER = r"""const fs=require('node:fs');
const spawn=require('node:child_process').spawn;
const signals=require('node:os').constants.signals;
const input=fs.readFileSync(0);
if(input.length>16384) throw Error('stdin limit');
const child=spawn('/usr/local/bin/node',['--no-addons',process.argv[1]],{cwd:'/workspace',shell:false,stdio:['pipe','pipe','pipe']});
const streams=[[],[]],sizes=[0,0],truncated=[false,false];
let overflow=false;
function capture(index,chunk) {
  if(overflow) return;
  const remaining=16384-sizes[index];
  const kept=chunk.subarray(0,Math.max(0,remaining));
  if(kept.length) streams[index].push(kept);
  sizes[index]+=kept.length;
  if(chunk.length>remaining) {
    truncated[index]=true; overflow=true; child.kill('SIGKILL');
    child.stdout.destroy(); child.stderr.destroy();
  }
}
child.stdout.on('data',chunk=>capture(0,chunk));
child.stderr.on('data',chunk=>capture(1,chunk));
child.stdin.on('error',()=>{});
child.once('error',()=>process.exit(1));
child.once('close',(code,signal)=>{
  const exitCode=code===null ? -(signals[signal]||255) : code;
  process.stdout.write(JSON.stringify({protocolVersion:'talentforge-process-output-v1',exitCode,stdoutBase64:Buffer.concat(streams[0]).toString('base64'),stderrBase64:Buffer.concat(streams[1]).toString('base64'),stdoutTruncated:truncated[0],stderrTruncated:truncated[1]}));
});
child.stdin.end(input);
"""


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
            columns = {row[1] for row in db.execute("PRAGMA table_info(execution_jobs)")}
            for name in ("purpose", "identity_json", "runtime_image"):
                if name not in columns:
                    db.execute(f"ALTER TABLE execution_jobs ADD COLUMN {name} TEXT")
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

    @staticmethod
    def _identity(request):
        return {
            "contract_version": request.contract_version,
            "run_id": str(request.run_id),
            "workspace_id": str(request.workspace_id),
            "task_id": request.task_id,
            "source_snapshot_hash": request.source_snapshot_hash,
        }

    def claim(self, request: ExecuteRequest, *, runtime_image=None, queued=False):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM execution_jobs WHERE run_id = ?", (str(request.run_id),)
            ).fetchone()
            if existing is None:
                active = db.execute(
                    """SELECT count(*) FROM execution_jobs
                       WHERE state IN ('queued','running','cancelling') OR cleanup_state = 'blocked'"""
                ).fetchone()[0]
                if active >= DEFAULT_LIMITS.max_concurrent_runs:
                    raise WorkerError("CAPACITY_REACHED", "Execution capacity is unavailable")
                db.execute(
                    """INSERT INTO execution_jobs
                       (run_id, workspace_id, fingerprint, state, cleanup_state,
                        purpose, identity_json, runtime_image, updated_at)
                       VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?)""",
                    (
                        str(request.run_id), str(request.workspace_id), request.fingerprint(),
                        "queued" if queued else "running", request.purpose,
                        json.dumps(self._identity(request)), runtime_image, self._now(),
                    ),
                )
                return "claimed", None
            row = existing
            if (
                row["workspace_id"] != str(request.workspace_id)
                or row["fingerprint"] != request.fingerprint()
                or row["runtime_image"] != runtime_image
            ):
                raise ContractError("RUN_CONFLICT", "Run identity is already bound to another request")
            if row["state"] in {"finished", "cancelled"} and row["observation_json"]:
                observation = RunObservation.model_validate_json(row["observation_json"])
                observation.validate_for(request)
                return "finished", observation
            if row["state"] in {"queued", "running", "cancelling"}:
                raise ContractError("RUN_IN_PROGRESS", "Run is already in progress")
            raise ContractError("RUN_TERMINAL", "Run has already reached a terminal state")

    def mark_running(self, run_id: UUID):
        with self.connect() as db:
            db.execute(
                """UPDATE execution_jobs SET
                   state = CASE WHEN cancellation_requested = 1 THEN 'cancelling' ELSE 'running' END,
                   updated_at = ? WHERE run_id = ? AND state = 'queued'""",
                (self._now(), str(run_id)),
            )

    def get(self, run_id: UUID, workspace_id: UUID):
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM execution_jobs WHERE run_id = ? AND workspace_id = ?",
                (str(run_id), str(workspace_id)),
            ).fetchone()
        if row is None or not row["identity_json"]:
            return None
        if row["observation_json"]:
            return RunObservation.model_validate_json(row["observation_json"])
        identity = json.loads(row["identity_json"])
        if row["state"] in {"failed", "cancelled"} and row["cleanup_state"] == "complete":
            return RunObservation(**identity, execution_state="finished", cleanup_state="complete", outcome="unavailable")
        state = {"queued": "queued", "running": "running"}.get(row["state"], "stopping")
        return RunObservation(**identity, execution_state=state, cleanup_state=row["cleanup_state"])

    def completed(self, request: ExecuteRequest):
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM execution_jobs WHERE run_id = ?",
                (str(request.run_id),),
            ).fetchone()
        if row is None:
            return None
        if (
            row["workspace_id"] != str(request.workspace_id)
            or row["fingerprint"] != request.fingerprint()
        ):
            raise ContractError("RUN_CONFLICT", "Run identity is already bound to another request")
        if row["state"] in {"finished", "cancelled"} and row["observation_json"]:
            observation = RunObservation.model_validate_json(row["observation_json"])
            observation.validate_for(request)
            return observation
        return None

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

    def request_cancel(self, run_id: UUID, workspace_id: UUID, *, include_submissions=False):
        with self.connect() as db:
            cursor = db.execute(
                """UPDATE execution_jobs SET cancellation_requested = 1,
                   state = CASE WHEN state = 'running' THEN 'cancelling' ELSE state END,
                   updated_at = ? WHERE run_id = ? AND workspace_id = ?
                     AND (purpose = 'preview' OR ? = 1)
                     AND state IN ('queued', 'running', 'cancelling')""",
                (self._now(), str(run_id), str(workspace_id), int(include_submissions)),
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

    def active_runs(self, workspace_id: UUID, *, include_submissions=False):
        with self.connect() as db:
            rows = db.execute(
                """SELECT run_id FROM execution_jobs WHERE workspace_id = ?
                   AND (purpose = 'preview' OR ? = 1)
                   AND state IN ('queued','running','cancelling')""",
                (str(workspace_id), int(include_submissions)),
            ).fetchall()
        return tuple(UUID(row["run_id"]) for row in rows)

    def recover_interrupted(self, driver: RuntimeDriver):
        with self.connect() as db:
            rows = db.execute(
                """SELECT run_id FROM execution_jobs
                   WHERE state IN ('queued','running','cancelling') OR cleanup_state = 'blocked'"""
            ).fetchall()
        for row in rows:
            run_id = UUID(row["run_id"])
            driver.cleanup_run(run_id)
            # A controller outage is infrastructure failure, not a candidate
            # cancellation or evidence of a failed hidden test.
            self.fail(run_id, cleanup_state="complete")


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

    def runtime_image(self, request):
        return self.gate.runtimes[request.runtime].image

    @staticmethod
    def _source_manifest(request):
        payload = json.dumps(
            [{"path": source.path, "content": source.content} for source in request.files],
            ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        if len(payload) > DEFAULT_LIMITS.internal_body_bytes:
            raise WorkerError("SOURCE_STAGE_FAILED", "Source files could not be staged")
        return payload

    def _create(self, request, test_case_id, name, runtime, deadline):
        limits = DEFAULT_LIMITS
        spec = runtime.spec
        remaining = max(0.0, deadline - time.monotonic())
        wall_deadline = datetime.now(timezone.utc).timestamp() + remaining
        keeper_args = (
            (*spec.fixed_args, "-c", _PYTHON_KEEPER, str(wall_deadline), str(remaining))
            if spec.identifier == "python-3.12"
            else (*spec.fixed_args, "-e", _NODE_KEEPER, str(wall_deadline), str(remaining))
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
            "--security-opt", "seccomp=builtin",
            "--ulimit", "core=0:0",
            "--ulimit", "nofile=64:64",
            "--user", f"{limits.keeper_uid}:{limits.keeper_gid}",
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
            "--workdir", "/",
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
        item = self._inspect_owned(container_id, run_id)
        if item is None or not item.get("State", {}).get("Running", True):
            return
        result = self._run_cli(self._command("kill", container_id), timeout=5)
        if result.returncode:
            item = self._inspect_owned(container_id, run_id)
            if item is not None and item.get("State", {}).get("Running", True):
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

    @staticmethod
    def _decode_output_frame(payload, test_case_id):
        """Validate candidate-controlled encoded streams, never CLI diagnostics."""
        try:
            frame = decode_body(payload, limit=_OUTPUT_PROTOCOL_BYTES)
            keys = {
                "protocolVersion", "exitCode", "stdoutBase64", "stderrBase64",
                "stdoutTruncated", "stderrTruncated",
            }
            if not isinstance(frame, dict) or set(frame) != keys:
                raise ValueError("Invalid process output fields")
            if frame["protocolVersion"] != _OUTPUT_PROTOCOL_VERSION:
                raise ValueError("Unsupported process output protocol")
            if type(frame["exitCode"]) is not int or not -255 <= frame["exitCode"] <= 255:
                raise ValueError("Invalid process exit code")
            if type(frame["stdoutTruncated"]) is not bool or type(frame["stderrTruncated"]) is not bool:
                raise ValueError("Invalid process output flags")
            limited = frame["stdoutTruncated"] or frame["stderrTruncated"]
            status = "output_limit" if limited else ("exited" if frame["exitCode"] == 0 else "runtime_error")
            # Reuse the private contract's canonical-base64 and byte ceilings.
            return CaseObservation(
                test_case_id=test_case_id, process_status=status,
                exit_code=frame["exitCode"], duration_ms=0,
                stdout_base64=frame["stdoutBase64"], stderr_base64=frame["stderrBase64"],
                stdout_truncated=frame["stdoutTruncated"], stderr_truncated=frame["stderrTruncated"],
            )
        except (ContractError, ValueError, TypeError):
            raise WorkerError("OUTPUT_PROTOCOL_INVALID", "Execution output is unavailable") from None

    def execute_case(self, request, test_case_id, stdin, deadline, cancel_event):
        if cancel_event.is_set():
            return ProcessResult("not_run", None, 0, b"", b"")
        if time.monotonic() >= deadline:
            return ProcessResult("timeout", None, 0, b"", b"")
        runtime = self.gate.runtimes[request.runtime]
        name = self._safe_container_name(request.run_id, test_case_id)
        container_id = self._create(request, test_case_id, name, runtime, deadline)
        with self._active_lock:
            self._active.setdefault(request.run_id, set()).add(container_id)
        started = time.monotonic()
        status = "runtime_error"
        exit_code = None
        stdout, stderr = bytearray(), bytearray()
        candidate_stdout, candidate_stderr = b"", b""
        stdout_truncated = stderr_truncated = False
        out_limit = threading.Event()
        err_limit = threading.Event()
        exec_process = None
        try:
            if cancel_event.is_set():
                raise _CaseCancelled
            if time.monotonic() >= deadline:
                raise _CaseTimedOut
            manifest = self._source_manifest(request)
            if cancel_event.is_set():
                raise _CaseCancelled
            if time.monotonic() >= deadline:
                raise _CaseTimedOut
            started_container = self._run_cli(self._command("start", container_id))
            if cancel_event.is_set():
                raise _CaseCancelled
            if started_container.returncode:
                raise WorkerError("CONTAINER_START_FAILED", "Execution container could not be started")
            if time.monotonic() >= deadline:
                raise _CaseTimedOut
            helper = _PYTHON_STAGER if request.runtime == "python-3.12" else _NODE_STAGER
            helper_option = "-c" if request.runtime == "python-3.12" else "-e"
            staged = self._run_cli(
                self._command(
                    "exec", "-i", "--user",
                    f"{DEFAULT_LIMITS.candidate_uid}:{DEFAULT_LIMITS.candidate_gid}",
                    "--workdir", "/", container_id, runtime.spec.executable,
                    *runtime.spec.fixed_args, helper_option, helper,
                ),
                input_data=manifest,
                timeout=max(0.001, min(10.0, deadline - time.monotonic())),
            )
            if cancel_event.is_set():
                raise _CaseCancelled
            if time.monotonic() >= deadline:
                raise _CaseTimedOut
            if staged.returncode:
                raise WorkerError("SOURCE_STAGE_FAILED", "Source files could not be staged")
            command = self._command(
                "exec", "-i", "--user",
                f"{DEFAULT_LIMITS.candidate_uid}:{DEFAULT_LIMITS.candidate_gid}",
                "--workdir", "/", container_id,
                runtime.spec.executable, *runtime.spec.fixed_args, helper_option,
                _PYTHON_OUTPUT_WRAPPER if request.runtime == "python-3.12" else _NODE_OUTPUT_WRAPPER,
                "/workspace/" + request.entry_point,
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
                    args=(exec_process.stdout, stdout, _OUTPUT_PROTOCOL_BYTES, out_limit),
                    daemon=True,
                ),
                threading.Thread(
                    target=self._drain,
                    args=(exec_process.stderr, stderr, _CLI_DIAGNOSTIC_BYTES, err_limit),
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
                    self._kill_owned(container_id, request.run_id)
                    raise WorkerError("OUTPUT_PROTOCOL_INVALID", "Execution output is unavailable")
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
            if cancel_event.is_set():
                status = "not_run"
                exit_code = None
            elif status == "timeout" or time.monotonic() >= deadline:
                status = "timeout"
                exit_code = None
            else:
                if out_limit.is_set() or err_limit.is_set():
                    raise WorkerError("OUTPUT_PROTOCOL_INVALID", "Execution output is unavailable")
                if exit_code != 0 or any(reader.is_alive() for reader in readers) or writer.is_alive():
                    raise WorkerError("RUNTIME_UNAVAILABLE", "Execution output is unavailable")
                output = self._decode_output_frame(bytes(stdout), test_case_id)
                status, exit_code = output.process_status, output.exit_code
                candidate_stdout = base64.b64decode(output.stdout_base64)
                candidate_stderr = base64.b64decode(output.stderr_base64)
                stdout_truncated, stderr_truncated = output.stdout_truncated, output.stderr_truncated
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
            status, exit_code, duration, candidate_stdout, candidate_stderr,
            stdout_truncated, stderr_truncated,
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
        claim, cached = self.store.claim(request, runtime_image=self._runtime_image(request))
        if claim == "finished":
            return cached
        return self._execute_claimed(request)

    def _runtime_image(self, request):
        resolve = getattr(self.driver, "runtime_image", None)
        return resolve(request) if resolve is not None else None

    def observe(self, run_id: UUID, workspace_id: UUID):
        return self.store.get(run_id, workspace_id)

    def cleanup_missing(self, run_id: UUID, workspace_id: UUID, deadline_at: datetime):
        """Reconcile a lost receipt only after new admission is impossible.

        Never remove a known run through a different workspace identity. Claims
        precede all Docker effects; expired requests cannot start a new case.
        """
        if deadline_at > datetime.now(timezone.utc):
            return False
        with self.store.connect() as db:
            row = db.execute(
                "SELECT workspace_id FROM execution_jobs WHERE run_id = ?", (str(run_id),),
            ).fetchone()
        if row is not None:
            return False
        self.driver.cleanup_run(run_id)
        return True

    def submit(self, request: ExecuteRequest):
        """Durably admit once; dispatch without keeping an HTTP request alive."""
        try:
            claim, cached = self.store.claim(
                request, runtime_image=self._runtime_image(request), queued=True,
            )
        except ContractError as exc:
            if exc.code != "RUN_IN_PROGRESS":
                raise
            return self.observe(request.run_id, request.workspace_id)
        if claim == "finished":
            return cached
        accepted = self.observe(request.run_id, request.workspace_id)

        def background():
            try:
                self._execute_claimed(request)
            except Exception as exc:
                # Never log source, hidden stdin/output, or exception text.
                log.error("Execution background run failed (%s)", type(exc).__name__)

        try:
            threading.Thread(target=background, daemon=True, name="execution-run").start()
        except RuntimeError:
            self.store.fail(request.run_id, cleanup_state="complete")
            raise WorkerError("RUNTIME_UNAVAILABLE", "Execution runtime is unavailable") from None
        return accepted

    def _execute_claimed(self, request: ExecuteRequest):
        self.store.mark_running(request.run_id)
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
            if not cancel_event.is_set() and time.monotonic() >= deadline:
                raise WorkerError("DEADLINE_ELAPSED", "Execution deadline elapsed before dispatch")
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

    def completed(self, request: ExecuteRequest):
        return self.store.completed(request)

    def cancel(self, run_id: UUID, workspace_id: UUID, *, include_submissions=False):
        with self._lock:
            if not self.store.request_cancel(
                run_id, workspace_id, include_submissions=include_submissions,
            ):
                return False
            event = self._events.get(run_id)
            if event is not None:
                event.set()
        if event is not None:
            self.driver.cancel(run_id)
        return True

    def cancel_workspace(self, workspace_id: UUID, *, include_submissions=False):
        for run_id in self.store.active_runs(workspace_id, include_submissions=include_submissions):
            self.cancel(run_id, workspace_id, include_submissions=include_submissions)

    def recover(self):
        self.driver.recover()
        self.store.recover_interrupted(self.driver)


def create_worker(gate: ExecutionGate, database_path: str | Path):
    if not gate.enabled:
        return None
    return ExecutionWorker(JobStore(database_path), DockerRuntimeDriver(gate))
