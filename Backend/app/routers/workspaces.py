"""Candidate-owned workspace lifecycle with durable, retryable provisioning."""
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Response
from psycopg.rows import dict_row

from app.database import get_connection
from app.dependencies import require_role
from app.execution_service import get_execution_service
from app.workspace_schemas import WorkspaceCreate, WorkspaceDetails, WorkspaceStatus

router = APIRouter(prefix="/workspaces", tags=["Workspaces"])
candidate_user = require_role("candidate")
logger = logging.getLogger(__name__)
TERMINAL = {"failed", "terminated", "expired"}


@contextmanager
def database():
    try:
        with get_connection() as connection:
            with connection.cursor(row_factory=dict_row) as cursor:
                yield connection, cursor
    except HTTPException:
        raise
    except Exception:
        logger.exception("Workspace database operation failed")
        raise HTTPException(503, "Workspace storage is unavailable")


def owned(cursor, workspace_id, user_id):
    cursor.execute(
        "SELECT w.* FROM workspace_sessions w JOIN candidates c ON c.id = w.candidate_id "
        "WHERE w.id = %s AND c.user_id = %s FOR UPDATE OF w",
        (workspace_id, user_id),
    )
    row = cursor.fetchone()
    if row is None:
        raise HTTPException(404, "Workspace not found")
    return row


def allowed(cursor, row):
    cursor.execute(
        "SELECT s.status FROM submissions s WHERE s.id = %s FOR SHARE",
        (row["submission_id"],),
    )
    submission = cursor.fetchone()
    if not submission or submission["status"] != "in_progress":
        raise HTTPException(409, "Assessment submission is no longer in progress")
    cursor.execute(
        "SELECT id FROM assessment_invitations WHERE candidate_id = %s AND assessment_id = %s "
        "AND accepted_at IS NOT NULL AND revoked_at IS NULL AND expires_at > CURRENT_TIMESTAMP "
        "LIMIT 1 FOR SHARE", (row["candidate_id"], row["assessment_id"]),
    )
    if cursor.fetchone() is None:
        raise HTTPException(403, "A valid accepted invitation is required")


def set_status(cursor, row, state):
    cursor.execute("UPDATE workspace_sessions SET status = %s WHERE id = %s", (state, row["id"]))
    row["status"] = state


def details(row):
    return {
        "workspaceId": row["id"], "assessmentId": row["assessment_id"],
        "taskId": row["task_id"], "submissionId": row["submission_id"],
        "status": row["status"], "createdAt": row["created_at"],
        "expiresAt": row["expires_at"], "lastSeenAt": row["last_seen_at"],
        "task": row["task_snapshot"], "files": [],
    }


def synchronize(cursor, row, execution):
    if row["status"] in TERMINAL:
        return
    if row["expires_at"] <= datetime.now(timezone.utc):
        execution.terminate(row["id"])
        set_status(cursor, row, "expired")
        return
    if row["status"] == "provisioning":
        result = execution.create(row["id"], {
            "workspaceId": str(row["id"]), "assessmentId": row["assessment_id"],
            "taskId": row["task_id"], "submissionId": row["submission_id"],
            "expiresAt": row["expires_at"].isoformat(), "task": row["task_snapshot"],
        })
    else:
        result = execution.status(row["id"])
    set_status(cursor, row, result["status"])


@router.post("", response_model=WorkspaceDetails, status_code=201)
def create_workspace(data: WorkspaceCreate, response: Response,
                     user=Depends(candidate_user), execution=Depends(get_execution_service)):
    with database() as (connection, cursor):
        # Serialize first creation for a candidate, including concurrent retries.
        cursor.execute("SELECT id FROM candidates WHERE user_id = %s FOR UPDATE", (user["id"],))
        candidate = cursor.fetchone()
        if not candidate:
            raise HTTPException(404, "Candidate profile not found")
        cursor.execute("SELECT * FROM workspace_sessions WHERE candidate_id = %s AND task_id = %s FOR UPDATE",
                       (candidate["id"], data.task_id))
        row = cursor.fetchone()
        if row:
            if row["assessment_id"] != data.assessment_id:
                raise HTTPException(404, "Task not found in assessment")
            allowed(cursor, row)
            if row["status"] in TERMINAL:
                raise HTTPException(409, "Workspace session has ended")
            response.status_code = 200
        else:
            cursor.execute(
                "SELECT t.*, a.duration FROM assessment_tasks t JOIN assessments a ON a.id = t.assessment_id "
                "WHERE t.id = %s AND t.assessment_id = %s AND a.status = 'published' FOR SHARE OF t, a",
                (data.task_id, data.assessment_id),
            )
            task = cursor.fetchone()
            if not task:
                raise HTTPException(404, "Published assessment task not found")
            if task["task_type"] != "coding":
                raise HTTPException(422, "Only coding tasks support workspaces")
            cursor.execute("SELECT id, started_at FROM submissions WHERE candidate_id = %s AND assessment_id = %s",
                           (candidate["id"], data.assessment_id))
            submission = cursor.fetchone()
            if not submission:
                raise HTTPException(409, "Start the assessment submission before opening a workspace")
            row = {"candidate_id": candidate["id"], "assessment_id": data.assessment_id,
                   "submission_id": submission["id"]}
            allowed(cursor, row)
            now = datetime.now(timezone.utc)
            started = submission["started_at"]
            # Legacy submission timestamps are stored without a zone; treat as UTC.
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            expires = min(started + timedelta(minutes=task["duration"]),
                          now + timedelta(seconds=task["time_limit_seconds"] or task["duration"] * 60))
            if expires <= now:
                raise HTTPException(409, "Assessment time limit has elapsed")
            snapshot = {"id": task["id"], "title": task["title"],
                        "description": task["description"], "instructions": task["instructions"].splitlines()}
            cursor.execute(
                "INSERT INTO workspace_sessions (id, candidate_id, assessment_id, task_id, submission_id, "
                "task_snapshot, expires_at) VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s) RETURNING *",
                (uuid4(), candidate["id"], data.assessment_id, data.task_id, submission["id"], json.dumps(snapshot), expires),
            )
            row = cursor.fetchone()
        # Persist the UUID before any external effect. A timeout can be retried
        # safely using the same execution-service idempotency identity.
        connection.commit()
        row = owned(cursor, row["id"], user["id"])
        allowed(cursor, row)
        synchronize(cursor, row, execution)
        return details(row)


@router.get("", response_model=list[WorkspaceDetails])
def list_workspaces(user=Depends(candidate_user)):
    with database() as (_, cursor):
        cursor.execute("SELECT w.* FROM workspace_sessions w JOIN candidates c ON c.id = w.candidate_id "
                       "WHERE c.user_id = %s ORDER BY w.created_at DESC LIMIT 100", (user["id"],))
        return [details(row) for row in cursor.fetchall()]


@router.get("/{workspace_id}", response_model=WorkspaceDetails)
def get_workspace(workspace_id: UUID, user=Depends(candidate_user), execution=Depends(get_execution_service)):
    with database() as (_, cursor):
        row = owned(cursor, workspace_id, user["id"])
        if row["status"] not in TERMINAL:
            allowed(cursor, row)
        synchronize(cursor, row, execution)
        return details(row)


@router.get("/{workspace_id}/status", response_model=WorkspaceStatus)
def workspace_status(workspace_id: UUID, user=Depends(candidate_user), execution=Depends(get_execution_service)):
    return get_workspace(workspace_id, user, execution)


@router.post("/{workspace_id}/heartbeat", response_model=WorkspaceStatus)
def heartbeat(workspace_id: UUID, user=Depends(candidate_user), execution=Depends(get_execution_service)):
    with database() as (_, cursor):
        row = owned(cursor, workspace_id, user["id"])
        allowed(cursor, row)
        synchronize(cursor, row, execution)
        if row["status"] not in TERMINAL:
            cursor.execute("UPDATE workspace_sessions SET last_seen_at = CURRENT_TIMESTAMP WHERE id = %s "
                           "RETURNING last_seen_at", (workspace_id,))
            row["last_seen_at"] = cursor.fetchone()["last_seen_at"]
        return details(row)


@router.delete("/{workspace_id}", response_model=WorkspaceStatus)
def terminate_workspace(workspace_id: UUID, user=Depends(candidate_user), execution=Depends(get_execution_service)):
    with database() as (_, cursor):
        row = owned(cursor, workspace_id, user["id"])
        # Ownership alone permits cleanup, even after invitation expiry/submission.
        if row["status"] not in {"terminated", "expired"}:
            execution.terminate(workspace_id)
            set_status(cursor, row, "terminated")
        return details(row)
