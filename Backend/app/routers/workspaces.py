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
from app.evaluation_service import normalize_task_score, score_test_results, snapshot_hash
from app.workspace_schemas import (
    WorkspaceCreate,
    WorkspaceDetails,
    WorkspaceExecutionFile,
    WorkspaceRunRequest,
    WorkspaceStatus,
)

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


def execute_workspace(cursor, connection, row, files, execution, commit=True):
    if row["status"] not in {"ready", "provisioning"}:
        raise HTTPException(409, "Workspace is not available for execution")
    allowed(cursor, row)

    cursor.execute(
        """SELECT * FROM coding_task_evaluation_configs WHERE task_id = %s""",
        (row["task_id"],),
    )
    config = cursor.fetchone()
    if config is None:
        raise HTTPException(501, "Coding evaluation is not configured for this task")

    cursor.execute(
        """SELECT * FROM coding_task_test_cases
           WHERE task_id = %s AND is_active = TRUE
           ORDER BY sort_order, id""",
        (row["task_id"],),
    )
    test_cases = cursor.fetchall()

    file_payload = [{"path": item.path, "content": item.content} for item in files]
    if sum(len(item["content"].encode("utf-8")) for item in file_payload) > 1_000_000:
        raise HTTPException(413, "The source snapshot exceeds the 1 MB execution limit")
    run_id = uuid4()
    payload = {
        "runId": str(run_id),
        "workspaceId": str(row["id"]),
        "assessmentId": row["assessment_id"],
        "taskId": row["task_id"],
        "submissionId": row["submission_id"],
        "requestId": str(run_id),
        "files": file_payload,
        "programmingLanguage": config["programming_language"],
        "runtime": config["runtime"],
        "entryPoint": config["entry_point"],
        "timeLimitSeconds": config["time_limit_seconds"],
        "memoryLimitMb": config["memory_limit_mb"],
        "executionMode": "all",
    }

    result = execution.execute(row["id"], payload)
    if result.workspace_id != row["id"] or result.task_id != row["task_id"]:
        raise HTTPException(502, "Execution result did not match the workspace task")
    if result.run_id != run_id:
        raise HTTPException(502, "Execution result run ID did not match the request")

    source_hash = snapshot_hash(file_payload)
    cursor.execute(
        """INSERT INTO coding_execution_runs
           (id, workspace_id, submission_id, task_id, request_id,
            programming_language, status, stdout, stderr, exit_code, duration_ms,
            source_snapshot_hash, source_snapshot, test_summary, result_version)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)
           ON CONFLICT (request_id) DO NOTHING
           RETURNING id""",
        (
            run_id, row["id"], row["submission_id"], row["task_id"], run_id,
            config["programming_language"], result.status.value,
            result.stdout, result.stderr, result.exit_code, result.duration_ms,
            source_hash, json.dumps(file_payload),
            json.dumps(result.test_summary), result.result_version,
        ),
    )
    inserted = cursor.fetchone()
    if inserted is None:
        raise HTTPException(409, "Execution request was already recorded")

    test_by_id = {test["id"]: test for test in test_cases}
    result_rows = []
    seen = set()
    for item in result.test_results:
        test_id = item.test_case_id
        if test_id in seen:
            continue
        seen.add(test_id)
        test = test_by_id.get(test_id)
        if test is None:
            continue
        is_public = test["visibility"] == "public"
        passed = item.status.value == "passed"
        maximum = min(test["weight"], 100000)
        earned = maximum if passed else 0
        if item.earned_points:
            earned = min(max(0, item.earned_points), maximum)
        result_rows.append({
            "test_case_id": test_id,
            "test_name": test["name"] if is_public else None,
            "status": item.status.value,
            "actual_output": item.actual_output if is_public else None,
            "expected_output": test["expected_output_json"] if is_public else None,
            "execution_time_ms": item.execution_time_ms,
            "earned_points": earned,
            "maximum_points": maximum,
            "error_message": item.error_message if is_public else None,
            "visibility": test["visibility"],
        })

    for test in test_cases:
        if test["id"] not in seen:
            is_public = test["visibility"] == "public"
            result_rows.append({
                "test_case_id": test["id"],
                "test_name": test["name"] if is_public else None,
                "status": "failed",
                "actual_output": None,
                "expected_output": test["expected_output_json"] if is_public else None,
                "execution_time_ms": 0,
                "earned_points": 0,
                "maximum_points": test["weight"],
                "error_message": None if is_public else None,
                "visibility": test["visibility"],
            })

    for item in result_rows:
        cursor.execute(
            """INSERT INTO coding_test_results
               (run_id, test_case_id, test_name, visibility, status,
                actual_output, expected_output, execution_time_ms,
                earned_points, maximum_points, error_message)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (run_id, test_case_id) DO NOTHING""",
            (
                run_id, item["test_case_id"], item["test_name"], item["visibility"],
                item["status"],
                json.dumps(item["actual_output"]) if item["actual_output"] is not None
                    else None,
                json.dumps(item["expected_output"]) if item["expected_output"] is not None
                    else None,
                item["execution_time_ms"], item["earned_points"],
                item["maximum_points"], item["error_message"],
            ),
        )

    summary = score_test_results(result_rows)
    final_score = normalize_task_score(
        summary["earned_points"], summary["maximum_points"], config["maximum_score"]
    )
    cursor.execute(
        "UPDATE coding_execution_runs SET test_summary = %s::jsonb WHERE id = %s",
        (json.dumps(summary), run_id),
    )
    cursor.execute(
        """INSERT INTO coding_evaluation_evidence
           (submission_id, task_id, execution_run_id, source_snapshot_hash,
            test_summary, execution_metadata, rubric_version)
           VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)
           ON CONFLICT (submission_id, task_id, execution_run_id) DO NOTHING""",
        (
            row["submission_id"], row["task_id"], run_id, source_hash,
            json.dumps(summary),
            json.dumps({
                "status": result.status.value,
                "exit_code": result.exit_code,
                "duration_ms": result.duration_ms,
                "programming_language": config["programming_language"],
                "runtime": config["runtime"],
                "entry_point": config["entry_point"],
                "result_version": result.result_version,
            }),
            config["rubric_version"],
        ),
    )
    cursor.execute(
        """INSERT INTO coding_evaluations
           (submission_id, task_id, deterministic_score, ai_score, final_score,
            evaluation_status, rubric_version, evaluated_at)
           VALUES (%s, %s, %s, NULL, %s, 'evaluated', %s, CURRENT_TIMESTAMP)
           ON CONFLICT (submission_id, task_id) DO UPDATE SET
            deterministic_score = EXCLUDED.deterministic_score,
            final_score = EXCLUDED.final_score,
            evaluation_status = EXCLUDED.evaluation_status,
            rubric_version = EXCLUDED.rubric_version,
            evaluated_at = EXCLUDED.evaluated_at""",
        (
            row["submission_id"], row["task_id"], final_score, final_score,
            config["rubric_version"],
        ),
    )
    if commit:
        connection.commit()

    public_results = []
    for item in result_rows:
        public_results.append({
            "test_case_id": item["test_case_id"],
            "test_name": item["test_name"],
            "status": item["status"],
            "actual_output": item["actual_output"] if item["visibility"] == "public" else None,
            "expected_output": item["expected_output"] if item["visibility"] == "public" else None,
            "execution_time_ms": item["execution_time_ms"],
            "earned_points": item["earned_points"],
            "maximum_points": item["maximum_points"],
            "error_message": item["error_message"] if item["visibility"] == "public" else None,
        })

    return {
        "run_id": str(run_id),
        "workspace_id": str(row["id"]),
        "task_id": row["task_id"],
        "status": result.status.value,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "exit_code": result.exit_code,
        "duration_ms": result.duration_ms,
        "timestamp": result.timestamp,
        "test_summary": summary,
        "test_results": public_results,
        "result_version": result.result_version,
        "deterministic_score": final_score,
    }


@router.post("/{workspace_id}/run")
def run_workspace(
    workspace_id: UUID,
    data: WorkspaceRunRequest,
    user=Depends(candidate_user),
    execution=Depends(get_execution_service),
):
    with database() as (connection, cursor):
        row = owned(cursor, workspace_id, user["id"])
        if row["status"] in TERMINAL:
            raise HTTPException(409, "Workspace session has ended")
        synchronize(cursor, row, execution)
        if row["status"] != "ready":
            raise HTTPException(409, "Workspace is not ready for execution")
        return execute_workspace(cursor, connection, row, data.files, execution)


@router.post("/{workspace_id}/submit")
def submit_workspace(
    workspace_id: UUID,
    data: WorkspaceRunRequest,
    user=Depends(candidate_user),
    execution=Depends(get_execution_service),
):
    with database() as (connection, cursor):
        row = owned(cursor, workspace_id, user["id"])
        if row["status"] in TERMINAL:
            raise HTTPException(409, "Workspace session has ended")
        synchronize(cursor, row, execution)
        if row["status"] != "ready":
            raise HTTPException(409, "Workspace is not ready for execution")
        execution_result = execute_workspace(
            cursor, connection, row, data.files, execution, commit=False
        )
        cursor.execute(
            """UPDATE submissions s SET status = 'submitted', submitted_at = CURRENT_TIMESTAMP
               FROM candidates c
               WHERE s.id = %s AND s.candidate_id = c.id AND c.user_id = %s
                 AND s.status = 'in_progress'
               RETURNING s.id""",
            (row["submission_id"], user["id"]),
        )
        submitted = cursor.fetchone()
        if submitted is None:
            raise HTTPException(409, "Submission is no longer in progress")
        connection.commit()
        return {
            "submissionId": row["submission_id"],
            "status": "submitted",
            "run": execution_result,
        }


@router.get("/{workspace_id}/runs/{run_id}")
def get_workspace_run(
    workspace_id: UUID,
    run_id: UUID,
    user=Depends(candidate_user),
):
    with database() as (_, cursor):
        row = owned(cursor, workspace_id, user["id"])
        cursor.execute(
            """SELECT r.* FROM coding_execution_runs r
               JOIN workspace_sessions w ON w.id = r.workspace_id
               JOIN candidates c ON c.id = w.candidate_id
               WHERE r.id = %s AND r.workspace_id = %s AND c.user_id = %s""",
            (run_id, workspace_id, user["id"]),
        )
        run = cursor.fetchone()
        if run is None:
            raise HTTPException(404, "Execution run not found")
        cursor.execute(
            """SELECT test_case_id, test_name, visibility, status,
                      actual_output, expected_output, execution_time_ms,
                      earned_points, maximum_points, error_message
               FROM coding_test_results
               WHERE run_id = %s
               ORDER BY id""",
            (run_id,),
        )
        test_rows = cursor.fetchall()
        public_results = []
        for test in test_rows:
            is_public = test["visibility"] == "public"
            public_results.append({
                "test_case_id": test["test_case_id"],
                "test_name": test["test_name"] if is_public else None,
                "status": test["status"],
                "actual_output": test["actual_output"] if is_public else None,
                "expected_output": test["expected_output"] if is_public else None,
                "execution_time_ms": test["execution_time_ms"],
                "earned_points": test["earned_points"],
                "maximum_points": test["maximum_points"],
                "error_message": test["error_message"] if is_public else None,
            })
        return {
            "run_id": str(run["id"]),
            "workspace_id": str(run["workspace_id"]),
            "task_id": run["task_id"],
            "status": run["status"],
            "stdout": run["stdout"],
            "stderr": run["stderr"],
            "exit_code": run["exit_code"],
            "duration_ms": run["duration_ms"],
            "timestamp": run["created_at"],
            "test_summary": run["test_summary"],
            "test_results": public_results,
            "result_version": run["result_version"],
        }
