import hashlib
import hmac
import json
import logging
import os
import sqlite3
import subprocess
import threading
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from ExecutionService.contract_v2 import ContractError, parse_execute_request
from ExecutionService.runtime_policy import DEFAULT_LIMITS
from ExecutionService.worker import (
    ExecutionGate,
    WorkerError,
    create_worker,
)

log = logging.getLogger(__name__)
lock = threading.RLock()
LABEL = "talentforge.workspace"
TERMINAL = {"terminated", "expired", "failed"}
execution_gate = ExecutionGate.from_environment()
execution_database = Path(
    os.getenv(
        "EXECUTION_JOBS_DB",
        str(Path(os.getenv("WORKSPACE_STATE_DB", "/data/sessions.sqlite3")).with_name(
            "execution-jobs.sqlite3"
        )),
    )
)
execution_worker = create_worker(execution_gate, execution_database)


class Provision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspaceId: UUID
    assessmentId: int = Field(gt=0)
    taskId: int = Field(gt=0)
    submissionId: int = Field(gt=0)
    expiresAt: AwareDatetime
    task: dict


def authenticate(authorization: str | None = Header(default=None)):
    secret = os.getenv("EXECUTION_SERVICE_TOKEN", "")
    if len(secret) < 32:
        raise HTTPException(503, "Execution service authentication is not configured")
    if not hmac.compare_digest((authorization or "").encode(), f"Bearer {secret}".encode()):
        raise HTTPException(401, "Invalid service credentials")


@contextmanager
def storage():
    path = Path(os.getenv("WORKSPACE_STATE_DB", "workspace-state/sessions.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, "
                           "fingerprint TEXT NOT NULL, expires REAL NOT NULL, state TEXT NOT NULL)")
        with connection:
            yield connection
    finally:
        connection.close()


class Docker:
    def command(self, *args):
        try:
            result = subprocess.run(["docker", *args], capture_output=True, text=True,
                                    timeout=6, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise HTTPException(503, "Docker is unavailable or timed out") from exc
        if result.returncode:
            # Do not expose daemon details or command output to the caller.
            raise HTTPException(503, "Docker operation failed; check service logs and image availability")
        return result.stdout.strip()

    def inspect(self, identifier):
        name = "tf-workspace-" + identifier
        ids = self.command("ps", "-aq", "--filter", f"name=^/{name}$").splitlines()
        if not ids:
            return None
        item = json.loads(self.command("inspect", ids[0]))[0]
        if item["Config"].get("Labels", {}).get(LABEL) != identifier:
            raise HTTPException(409, "Workspace container name is already in use")
        return item

    def create(self, identifier, expiry):
        # A fixed trusted process exits at expiry even if this service is down.
        lifetime = "import sys,time; time.sleep(max(0,float(sys.argv[1])-time.time()))"
        self.command(
            "create", "--name", "tf-workspace-" + identifier,
            "--label", f"{LABEL}={identifier}", "--label", f"talentforge.expires={expiry}",
            "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true", "--user", "65534:65534",
            "--memory", "256m", "--memory-swap", "256m", "--cpus", "0.5",
            "--pids-limit", "64", "--restart", "no", "--log-driver", "none",
            "--tmpfs", "/workspace:rw,nosuid,nodev,size=64m,mode=1777",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=16m,mode=1777", "--workdir", "/workspace",
            "--pull", "never", "--entrypoint", "python",
            os.getenv("WORKSPACE_IMAGE", "python:3.12-alpine"), "-c", lifetime, str(expiry),
        )

    def start(self, identifier):
        self.command("start", "tf-workspace-" + identifier)

    def remove(self, identifier):
        item = self.inspect(identifier)
        if item:
            # Inspect validates ownership; remove by immutable ID, not a name.
            self.command("rm", "-f", item["Id"])


docker = Docker()


def change(db, identifier, state):
    db.execute("UPDATE sessions SET state = ? WHERE id = ?", (state, identifier))
    db.commit()
    return {"status": state}


def reconcile(db, row):
    identifier, state = row["id"], row["state"]
    if state in {"terminated", "expired"}:
        return {"status": state}
    expired = row["expires"] <= datetime.now(timezone.utc).timestamp()
    if state == "terminating" or expired:
        if execution_worker is not None:
            execution_worker.cancel_workspace(UUID(identifier))
        docker.remove(identifier)
        return change(db, identifier, "expired" if expired else "terminated")
    if state == "failed":
        return {"status": state}
    item = docker.inspect(identifier)
    if item is None:
        if state == "ready":
            return change(db, identifier, "failed")
        docker.create(identifier, row["expires"])
        docker.start(identifier)
    elif item["State"]["Status"] == "created":
        docker.start(identifier)
    elif not item["State"]["Running"]:
        return change(db, identifier, "failed")
    # Verify the container is actually running before claiming readiness.
    item = docker.inspect(identifier)
    if not item or not item["State"]["Running"]:
        return change(db, identifier, "failed")
    return change(db, identifier, "ready")


def sweep():
    with lock, storage() as db:
        rows = db.execute("SELECT * FROM sessions WHERE state = 'terminating' OR "
                          "(state NOT IN ('terminated', 'expired') AND expires <= ?)",
                          (datetime.now(timezone.utc).timestamp(),)).fetchall()
        for row in rows:
            try:
                reconcile(db, row)
            except Exception:
                log.exception("Workspace cleanup failed; will retry")


@asynccontextmanager
async def lifespan(app):
    stop = threading.Event()
    if execution_worker is not None:
        execution_worker.recover()

    def cleanup_loop():
        while not stop.is_set():
            try:
                sweep()
            except Exception:
                log.exception("Workspace sweeper unavailable; will retry")
            stop.wait(10)

    thread = threading.Thread(target=cleanup_loop, daemon=True)
    thread.start()
    yield
    stop.set()
    thread.join(timeout=7)


app = FastAPI(title="TalentForge Docker Workspace Service", lifespan=lifespan)


@app.get("/health")
def health():
    docker.command("info", "--format", "{{.ServerVersion}}")
    return {"status": "healthy"}


@app.put("/workspaces/{workspace_id}", dependencies=[Depends(authenticate)])
def provision(workspace_id: UUID, data: Provision):
    if workspace_id != data.workspaceId:
        raise HTTPException(422, "Workspace IDs must match")
    identifier = str(workspace_id)
    fingerprint = hashlib.sha256(data.model_dump_json().encode()).hexdigest()
    with lock, storage() as db:
        row = db.execute("SELECT * FROM sessions WHERE id = ?", (identifier,)).fetchone()
        if row is None:
            if data.expiresAt <= datetime.now(timezone.utc):
                raise HTTPException(409, "Workspace deadline has elapsed")
            active = db.execute("SELECT count(*) FROM sessions WHERE state IN ('provisioning','ready','terminating')").fetchone()[0]
            if active >= int(os.getenv("MAX_WORKSPACES", "20")):
                raise HTTPException(503, "Workspace capacity reached")
            db.execute("INSERT INTO sessions VALUES (?, ?, ?, 'provisioning')",
                       (identifier, fingerprint, data.expiresAt.timestamp()))
            db.commit()
            row = db.execute("SELECT * FROM sessions WHERE id = ?", (identifier,)).fetchone()
        elif row["fingerprint"] != fingerprint:
            raise HTTPException(409, "Workspace configuration cannot change")
        return reconcile(db, row)


@app.get("/workspaces/{workspace_id}", dependencies=[Depends(authenticate)])
def status(workspace_id: UUID):
    with lock, storage() as db:
        row = db.execute("SELECT * FROM sessions WHERE id = ?", (str(workspace_id),)).fetchone()
        if row is None:
            raise HTTPException(404, "Workspace not found")
        return reconcile(db, row)


@app.delete("/workspaces/{workspace_id}", status_code=204, dependencies=[Depends(authenticate)])
def terminate(workspace_id: UUID):
    identifier = str(workspace_id)
    with lock, storage() as db:
        row = db.execute("SELECT * FROM sessions WHERE id = ?", (identifier,)).fetchone()
        if row is None:
            # A tombstone also prevents a delayed PUT from creating a deleted ID.
            db.execute("INSERT INTO sessions VALUES (?, '', 0, 'terminated')", (identifier,))
        elif row["state"] not in {"terminated", "expired"}:
            if execution_worker is not None:
                execution_worker.cancel_workspace(workspace_id)
            change(db, identifier, "terminating")
            docker.remove(identifier)
            change(db, identifier, "terminated")
    return Response(status_code=204)


async def _read_limited_body(request: Request, limit: int):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "Execution request exceeds the permitted size")
        body.extend(chunk)
    return bytes(body)


def _require_execution_worker():
    if execution_worker is None or not execution_gate.enabled:
        raise HTTPException(404, "Execution operation is unavailable")
    return execution_worker


@app.post("/workspaces/{workspace_id}/execute", dependencies=[Depends(authenticate)])
async def execute(workspace_id: UUID, request: Request):
    worker = _require_execution_worker()
    try:
        data = await _read_limited_body(request, DEFAULT_LIMITS.internal_body_bytes)
        contract = parse_execute_request(
            data,
            content_type=request.headers.get("content-type", ""),
            content_encoding=request.headers.get("content-encoding"),
        )
    except ContractError as exc:
        raise HTTPException(422, exc.args[0]) from None
    if contract.workspace_id != workspace_id:
        raise HTTPException(409, "Workspace identity does not match")

    # Identity is checked before cache access; completed receipts remain readable
    # after the workspace lease has ended without admitting new work.
    try:
        cached = worker.completed(contract)
    except ContractError as exc:
        raise HTTPException(409, exc.args[0]) from None
    if cached is not None:
        return cached.model_dump(mode="json")

    now = datetime.now(timezone.utc)
    with lock, storage() as db:
        session = db.execute(
            "SELECT expires, state FROM sessions WHERE id = ?", (str(workspace_id),)
        ).fetchone()
        if session is None:
            raise HTTPException(404, "Workspace not found")
        accepted_submission = (
            contract.purpose == "task_submission"
            and contract.accepted_at.timestamp() < session["expires"]
            and session["state"] in {"ready", "expired", "terminated"}
        )
        if session["state"] != "ready" and not accepted_submission:
            raise HTTPException(409, "Workspace is not ready for execution")
        expires = datetime.fromtimestamp(session["expires"], timezone.utc)
        if contract.accepted_at >= expires:
            raise HTTPException(409, "Execution was accepted after the workspace deadline")
        try:
            contract.validate_admission(
                workspace_id=workspace_id,
                now=now,
                workspace_expires_at=expires,
            )
        except ContractError as exc:
            raise HTTPException(409, exc.args[0]) from None
    try:
        dispatch = worker.submit if request.headers.get("prefer") == "respond-async" else worker.execute
        observation = await run_in_threadpool(dispatch, contract)
    except ContractError as exc:
        status = 409 if exc.code in {"RUN_CONFLICT", "RUN_IN_PROGRESS", "RUN_TERMINAL"} else 422
        raise HTTPException(status, exc.args[0]) from None
    except WorkerError as exc:
        log.error("Execution worker failed: %s", exc.code)
        raise HTTPException(503, "Execution worker is unavailable") from None
    return observation.model_dump(mode="json")


@app.get(
    "/workspaces/{workspace_id}/runs/{run_id}",
    dependencies=[Depends(authenticate)],
)
def get_execution(workspace_id: UUID, run_id: UUID, deadline_at: AwareDatetime | None = Query(default=None, alias="deadlineAt")):
    if execution_worker is None or not execution_gate.enabled:
        raise HTTPException(503, "Execution results are unavailable")
    worker = execution_worker
    observation = worker.observe(run_id, workspace_id)
    if observation is None:
        if deadline_at is not None:
            try:
                if worker.cleanup_missing(run_id, workspace_id, deadline_at):
                    raise HTTPException(404, "Execution record is missing; owned resources were cleaned",
                                        headers={"X-TalentForge-Cleanup": "complete"})
            except WorkerError:
                raise HTTPException(503, "Execution cleanup is not confirmed") from None
        raise HTTPException(404, "Execution run not found")
    return observation.model_dump(mode="json")


@app.delete(
    "/workspaces/{workspace_id}/runs/{run_id}",
    status_code=202,
    dependencies=[Depends(authenticate)],
)
def cancel_execution(workspace_id: UUID, run_id: UUID):
    if execution_worker is None or not execution_gate.enabled:
        raise HTTPException(503, "Execution cancellation is unavailable")
    worker = execution_worker
    try:
        observation = worker.observe(run_id, workspace_id)
        if observation is not None and observation.execution_state == "finished":
            return {"status": "cancelled" if observation.outcome == "cancelled" else "completed"}
        cancelled = worker.cancel(run_id, workspace_id)
    except WorkerError as exc:
        log.error("Execution cancellation failed: %s", exc.code)
        raise HTTPException(503, "Execution worker is unavailable") from None
    if not cancelled:
        raise HTTPException(404, "Execution run not found")
    return {"status": "cancelling"}
