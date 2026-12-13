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

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

log = logging.getLogger(__name__)
lock = threading.RLock()
LABEL = "talentforge.workspace"
TERMINAL = {"terminated", "expired", "failed"}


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
            change(db, identifier, "terminating")
            docker.remove(identifier)
            change(db, identifier, "terminated")
    return Response(status_code=204)
