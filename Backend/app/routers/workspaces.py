"""Candidate-owned workspace lifecycle with durable, retryable provisioning."""
import base64
import hashlib
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import APIRouter, Depends, HTTPException, Response
from psycopg.rows import dict_row

from app.database import get_connection
from app.dependencies import require_role
from app.evaluation_schemas import ExecutionResult, TestResultInput
from app.execution_service import (
    ExecutionReceipt, ExecutionProgress, get_execution_service,
    _validate_execute_payload as validate_execute_payload,
)
from app.evaluation_service import (
    normalize_comparison,
    normalize_task_score,
    score_test_results,
    snapshot_hash,
)
from app.workspace_schemas import (
    WorkspaceCreate,
    WorkspaceDetails,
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
    except Exception as exc:
        # psycopg diagnostics may include private source/test data in a failing
        # row. Never log exception messages, parameters, or tracebacks here.
        logger.error("Workspace storage failed (%s)", type(exc).__name__)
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
        "task": row["task_snapshot"], "files": row["task_snapshot"].get("starterFiles", []),
    }


def synchronize(cursor, row, execution, connection):
    if row["status"] in TERMINAL:
        return
    connection.commit()
    if row["expires_at"] <= datetime.now(timezone.utc):
        execution.terminate(row["id"])
        result = {"status": "expired"}
    elif row["status"] == "provisioning":
        result = execution.create(row["id"], {
            "workspaceId": str(row["id"]), "assessmentId": row["assessment_id"],
            "taskId": row["task_id"], "submissionId": row["submission_id"],
            "expiresAt": row["expires_at"].isoformat(), "task": row["task_snapshot"],
        })
    else:
        result = execution.status(row["id"])
    cursor.execute("SELECT * FROM workspace_sessions WHERE id = %s FOR UPDATE", (row["id"],))
    row.update(cursor.fetchone())
    if row["status"] not in TERMINAL:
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
                "SELECT path, content FROM coding_task_starter_files WHERE task_id = %s ORDER BY sort_order, id",
                (data.task_id,),
            )
            starter_files = cursor.fetchall()
            # Reuse the public upload validator for Member 3 starter content.
            try:
                starter = WorkspaceRunRequest(files=starter_files)
            except ValueError:
                raise HTTPException(422, "Configured starter files violate the execution source policy") from None
            snapshot["starterFiles"] = [item.model_dump() for item in starter.files]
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
        synchronize(cursor, row, execution, connection)
        return details(row)


@router.get("", response_model=list[WorkspaceDetails])
def list_workspaces(user=Depends(candidate_user)):
    with database() as (connection, cursor):
        cursor.execute("SELECT w.* FROM workspace_sessions w JOIN candidates c ON c.id = w.candidate_id "
                       "WHERE c.user_id = %s ORDER BY w.created_at DESC LIMIT 100", (user["id"],))
        return [details(row) for row in cursor.fetchall()]


@router.get("/{workspace_id}", response_model=WorkspaceDetails)
def get_workspace(workspace_id: UUID, user=Depends(candidate_user), execution=Depends(get_execution_service)):
    with database() as (connection, cursor):
        row = owned(cursor, workspace_id, user["id"])
        if row["status"] not in TERMINAL:
            allowed(cursor, row)
        synchronize(cursor, row, execution, connection)
        return details(row)


@router.get("/{workspace_id}/status", response_model=WorkspaceStatus)
def workspace_status(workspace_id: UUID, user=Depends(candidate_user), execution=Depends(get_execution_service)):
    return get_workspace(workspace_id, user, execution)


@router.post("/{workspace_id}/heartbeat", response_model=WorkspaceStatus)
def heartbeat(workspace_id: UUID, user=Depends(candidate_user), execution=Depends(get_execution_service)):
    with database() as (connection, cursor):
        row = owned(cursor, workspace_id, user["id"])
        allowed(cursor, row)
        synchronize(cursor, row, execution, connection)
        if row["status"] not in TERMINAL:
            cursor.execute("UPDATE workspace_sessions SET last_seen_at = CURRENT_TIMESTAMP WHERE id = %s "
                           "RETURNING last_seen_at", (workspace_id,))
            row["last_seen_at"] = cursor.fetchone()["last_seen_at"]
        return details(row)


@router.delete("/{workspace_id}", response_model=WorkspaceStatus)
def terminate_workspace(workspace_id: UUID, user=Depends(candidate_user), execution=Depends(get_execution_service)):
    with database() as (connection, cursor):
        row = owned(cursor, workspace_id, user["id"])
        # Ownership alone permits cleanup, even after invitation expiry/submission.
        if row["status"] not in {"terminated", "expired"}:
            connection.commit()
            execution.terminate(workspace_id)
            row = owned(cursor, workspace_id, user["id"])
            set_status(cursor, row, "terminated")
        return details(row)


def _canonical_json(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _utc_timestamp(value):
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="auto").replace("+00:00", "Z")


def _runtime_identity(config):
    runtime_aliases = {
        "python-3.12": ("python", "python-3.12"),
        "python:3.12-alpine": ("python", "python-3.12"),
        "python 3.12": ("python", "python-3.12"),
        "node-22": ("javascript", "node-22"),
        "node:22": ("javascript", "node-22"),
        "node:22-alpine": ("javascript", "node-22"),
        "node.js 22": ("javascript", "node-22"),
    }
    configured = str(config["runtime"]).strip().lower()
    runtime = runtime_aliases.get(configured)
    language = str(config["programming_language"]).strip().lower()
    language_aliases = {
        "python": "python",
        "python 3.12": "python",
        "javascript": "javascript",
        "node": "javascript",
        "node.js": "javascript",
    }
    if runtime is None or language_aliases.get(language) != runtime[0]:
        raise HTTPException(422, "Task runtime is not supported by the execution policy")
    if config["memory_limit_mb"] != 256:
        raise HTTPException(422, "Task memory profile is not supported by the execution policy")
    return runtime


def _manifest_fingerprint(test_cases, config):
    manifest_tests = []
    for test in test_cases:
        stdin = _canonical_json(test["input_json"]) + "\n"
        expected_output = _canonical_json(test["expected_output_json"])
        if len(expected_output.encode("utf-8")) > 16_384:
            raise HTTPException(422, "A configured expected output exceeds the evaluation limit")
        manifest_tests.append({
            "testCaseId": test["id"],
            "name": test["name"],
            "visibility": test["visibility"],
            "stdin": stdin,
            "expectedOutput": test["expected_output_json"],
            "comparisonRule": test["comparison_rule"],
            "weight": test["weight"],
            "timeoutSeconds": test["timeout_seconds"],
        })
    manifest = {
        "maximumScore": config["maximum_score"],
        "rubricVersion": config["rubric_version"],
        "tests": manifest_tests,
    }
    return hashlib.sha256(_canonical_json(manifest).encode("utf-8")).hexdigest()


def _request_fingerprint(payload):
    canonical = dict(payload)
    canonical["files"] = sorted(canonical["files"], key=lambda item: item["path"])
    return hashlib.sha256(_canonical_json(canonical).encode("utf-8")).hexdigest()


def _build_execute_payload(
    row,
    config,
    test_cases,
    file_payload,
    request_id,
    purpose,
    accepted_at,
    deadline_at,
    test_manifest_version,
):
    programming_language, runtime = _runtime_identity(config)
    if not file_payload:
        raise HTTPException(422, "At least one source file is required")
    if not test_cases or len(test_cases) > 50:
        raise HTTPException(422, "The task must have between 1 and 50 active test cases")
    tests = []
    total_stdin_bytes = 0
    for test in test_cases:
        stdin = _canonical_json(test["input_json"]) + "\n"
        stdin_bytes = len(stdin.encode("utf-8"))
        if stdin_bytes > 16_384:
            raise HTTPException(422, "A configured test input exceeds the execution limit")
        total_stdin_bytes += stdin_bytes
        tests.append({
            "testCaseId": test["id"],
            "visibility": test["visibility"],
            "stdin": stdin,
            "timeoutSeconds": test["timeout_seconds"],
        })
    if total_stdin_bytes > 262_144:
        raise HTTPException(422, "Configured test inputs exceed the aggregate execution limit")
    if purpose == "preview" and any(test["visibility"] != "public" for test in test_cases):
        raise HTTPException(500, "Preview execution cannot include private test cases")

    return {
        "contractVersion": "talentforge-execution-v2",
        "runId": str(request_id),
        "requestId": str(request_id),
        "workspaceId": str(row["id"]),
        "assessmentId": row["assessment_id"],
        "taskId": row["task_id"],
        "submissionId": row["submission_id"],
        "purpose": purpose,
        "acceptedAt": _utc_timestamp(accepted_at),
        "deadlineAt": _utc_timestamp(deadline_at),
        "sourceSnapshotHash": snapshot_hash(file_payload),
        "files": file_payload,
        "programmingLanguage": programming_language,
        "runtime": runtime,
        "runtimePolicyVersion": "runtime-policy-v1",
        "entryPoint": config["entry_point"],
        "timeLimitSeconds": config["time_limit_seconds"],
        "memoryLimitMb": config["memory_limit_mb"],
        "executionMode": "candidate_visible" if purpose == "preview" else "all",
        "testManifestVersion": str(test_manifest_version),
        "tests": tests,
    }


def _json_value(value):
    if not isinstance(value, str):
        return value

    def reject_constant(_):
        raise ValueError("Non-finite JSON value")

    def finite_float(value):
        number = float(value)
        if not (-float("inf") < number < float("inf")):
            raise ValueError("Non-finite JSON value")
        return number

    try:
        decoded = json.loads(value, parse_constant=reject_constant, parse_float=finite_float)
        # Process output is untrusted even when its enclosing receipt is valid.
        # Keep parsed JSON within the public schema's recursion budget and reject
        # escaped lone surrogates before response serialization. Unsafe values
        # remain ordinary captured text rather than breaking durable ingestion.
        pending = [(decoded, 0)]
        nodes = 0
        while pending:
            item, depth = pending.pop()
            nodes += 1
            if depth > 32 or nodes > 10_000:
                raise ValueError("Output JSON exceeds the structural limit")
            if isinstance(item, str):
                item.encode("utf-8")
            elif isinstance(item, dict):
                pending.extend((key, depth + 1) for key in item)
                pending.extend((child, depth + 1) for child in item.values())
            elif isinstance(item, list):
                pending.extend((child, depth + 1) for child in item)
        return decoded
    except (ValueError, RecursionError):
        return value.rstrip("\r\n")


def _bounded_output(parts):
    encoded = "".join(parts).replace("\x00", "\ufffd").encode("utf-8")[:65_536]
    return encoded.decode("utf-8", errors="ignore")


def _public_run_result(cursor, run):
    cursor.execute(
        """SELECT test_case_id, test_name, status, actual_output, expected_output,
                  execution_time_ms, earned_points, maximum_points, error_message
           FROM coding_test_results
           WHERE run_id = %s AND visibility = 'public'
           ORDER BY id""",
        (run["id"],),
    )
    public_results = [
        {
            "test_case_id": test["test_case_id"],
            "test_name": test["test_name"],
            "status": test["status"],
            "actual_output": _json_value(test["actual_output"]),
            "expected_output": _json_value(test["expected_output"]),
            "execution_time_ms": test["execution_time_ms"],
            "earned_points": test["earned_points"],
            "maximum_points": test["maximum_points"],
            "error_message": test["error_message"],
        }
        for test in cursor.fetchall()
    ]
    candidate_summary = dict(run["candidate_test_summary"] or {})
    deterministic_score = candidate_summary.pop("deterministic_score", 0)
    candidate_status = candidate_summary.pop("execution_status", "completed")
    candidate_exit_code = candidate_summary.pop("exit_code", None)
    candidate_duration_ms = candidate_summary.pop("duration_ms", None)
    return {
        "run_id": str(run["id"]),
        "workspace_id": str(run["workspace_id"]),
        "task_id": run["task_id"],
        "status": candidate_status,
        "stdout": run["candidate_stdout"],
        "stderr": run["candidate_stderr"],
        "exit_code": candidate_exit_code,
        "duration_ms": candidate_duration_ms,
        "timestamp": run["created_at"],
        "test_summary": candidate_summary,
        "test_results": public_results,
        "result_version": run["result_version"],
        "deterministic_score": deterministic_score,
    }


def _pending_run(payload, state="queued"):
    return {
        "run_id": payload["runId"], "workspace_id": payload["workspaceId"],
        "task_id": payload["taskId"], "status": state,
        "stdout": "", "stderr": "", "test_results": [],
    }


def execute_workspace(cursor, connection, row, files, execution, request_id, purpose, *, wait=True):
    file_payload = sorted(
        ({"path": item.path, "content": item.content} for item in files),
        key=lambda item: item["path"],
    )
    source_hash = snapshot_hash(file_payload)
    cursor.execute(
        "SELECT * FROM coding_execution_receipts WHERE request_id = %s FOR UPDATE",
        (request_id,),
    )
    stored = cursor.fetchone()
    if stored is not None:
        if (
            stored["workspace_id"] != row["id"]
            or stored["purpose"] != purpose
            or stored["source_snapshot_hash"] != source_hash
        ):
            raise HTTPException(409, "Request ID is already bound to different execution inputs")
        # Replays use the originally admitted settings and test manifest, even if
        # an employer edits tests or the assessment has since been finalized.
        payload = stored["request_payload"]
        grading = stored["grading_snapshot"]
        if not payload or not grading:
            raise HTTPException(409, "Legacy execution receipt cannot be safely replayed")
        if stored["state"] in {"completed", "cancelled"}:
            cursor.execute("SELECT * FROM coding_execution_runs WHERE id = %s", (request_id,))
            run = cursor.fetchone()
            if run is not None:
                return _public_run_result(cursor, run)
        if stored["state"] == "failed":
            raise HTTPException(409, "Execution request reached a terminal failure")
    else:
        allowed(cursor, row)
        if row["status"] != "ready":
            raise HTTPException(409, "Workspace is not ready for execution")
        cursor.execute(
            "SELECT * FROM coding_task_evaluation_configs WHERE task_id = %s FOR SHARE",
            (row["task_id"],),
        )
        config = cursor.fetchone()
        if config is None:
            raise HTTPException(501, "Coding evaluation is not configured for this task")
        _runtime_identity(config)
        cursor.execute(
            "SELECT * FROM coding_task_test_cases WHERE task_id = %s AND is_active = TRUE ORDER BY sort_order, id FOR SHARE",
            (row["task_id"],),
        )
        all_tests = cursor.fetchall()
        test_cases = all_tests if purpose == "task_submission" else [
            test for test in all_tests if test["visibility"] == "public"
        ]
        cursor.execute(
            "SELECT request_id FROM coding_execution_receipts WHERE workspace_id = %s "
            "AND state IN ('pending', 'cancelling') LIMIT 1",
            (row["id"],),
        )
        if cursor.fetchone() is not None:
            raise HTTPException(409, "Another workspace execution is still active")
        accepted_at = datetime.now(timezone.utc)
        expires_at = row["expires_at"]
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= accepted_at:
            raise HTTPException(409, "Workspace execution deadline has elapsed")
        # Accepted task grading has its own bounded deadline and can survive the
        # workspace lease ending. Preview remains capped by the workspace lease.
        deadline_at = accepted_at + timedelta(seconds=config["time_limit_seconds"])
        if purpose == "preview":
            deadline_at = min(deadline_at, expires_at)
        try:
            manifest_hash = _manifest_fingerprint(test_cases, config)
            version = uuid5(NAMESPACE_URL, f"talentforge-execution-manifest:{purpose}:{manifest_hash}")
            payload = _build_execute_payload(
                row, config, test_cases, file_payload, request_id, purpose,
                accepted_at, deadline_at, version,
            )
            validate_execute_payload(row["id"], payload)
            grading = {"config": config, "tests": test_cases}
            # Store only JSON-compatible columns; DB timestamps are not needed
            # for comparison. Hidden expectations stay exclusively in PostgreSQL.
            grading = json.loads(json.dumps(grading, default=str, allow_nan=False))
        except (ValueError, TypeError, UnicodeEncodeError) as exc:
            raise HTTPException(422, "Execution inputs are not valid bounded JSON") from exc
        cursor.execute(
            """INSERT INTO coding_execution_receipts
               (request_id, workspace_id, submission_id, task_id, purpose,
                source_snapshot_hash, request_fingerprint, manifest_fingerprint,
                test_manifest_version, accepted_at, deadline_at, state,
                request_payload, grading_snapshot)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s::jsonb, %s::jsonb)
               ON CONFLICT (request_id) DO NOTHING RETURNING request_id""",
            (request_id, row["id"], row["submission_id"], row["task_id"], purpose,
             source_hash, _request_fingerprint(payload), manifest_hash, version,
             accepted_at, deadline_at, json.dumps(payload), json.dumps(grading)),
        )
        if cursor.fetchone() is None:
            raise HTTPException(409, "Request ID is already bound to another execution")
    # No PostgreSQL lock or transaction spans the execution service request.
    connection.commit()
    if stored is not None:
        return _retrieve_execution(cursor, connection, row, stored, execution)
    try:
        observation = execution.execute(row["id"], payload) if wait else execution.execute(
            row["id"], payload, wait=False
        )
    except HTTPException as exc:
        if exc.status_code in {422, 501}:
            # An explicit admission rejection is terminal. Transport/identity
            # failures and 409 in-progress responses stay pending for recovery.
            cursor.execute(
                "UPDATE coding_execution_receipts SET state = 'failed', updated_at = CURRENT_TIMESTAMP "
                "WHERE request_id = %s AND state = 'pending'", (request_id,),
            )
            connection.commit()
        raise
    return _record_observation(cursor, connection, row, payload, grading, observation)


def _record_observation(cursor, connection, row, payload, grading, receipt):
    if not isinstance(receipt, (ExecutionReceipt, ExecutionProgress)):
        raise HTTPException(502, "Execution service returned an invalid receipt")
    try:
        receipt.validate_for(row["id"], payload)
    except (ValueError, KeyError) as exc:
        raise HTTPException(502, "Execution receipt did not match the admitted request") from exc
    if isinstance(receipt, ExecutionProgress):
        return _pending_run(payload, {"stopping": "cancelling"}.get(receipt.execution_state, receipt.execution_state))
    # Serialize result ingestion, including POST retry racing a GET poll. The
    # network call has already completed and cannot hold this database lock.
    cursor.execute(
        "SELECT state FROM coding_execution_receipts WHERE request_id = %s FOR UPDATE",
        (payload["runId"],),
    )
    cursor.execute("SELECT * FROM coding_execution_runs WHERE id = %s", (payload["runId"],))
    stored_run = cursor.fetchone()
    if stored_run is not None:
        return _public_run_result(cursor, stored_run)
    config, test_cases = grading["config"], grading["tests"]
    programming_language, approved_runtime = _runtime_identity(config)
    file_payload = payload["files"]
    request_id = UUID(payload["runId"])
    purpose = payload["purpose"]
    source_hash = payload["sourceSnapshotHash"]

    observations = {case.test_case_id: case for case in receipt.case_observations}
    result_rows = []
    public_stdout = []
    public_stderr = []
    for test in test_cases:
        observation = observations.get(test["id"])
        if observation is None:
            status = "skipped" if receipt.outcome == "cancelled" else "error"
            stdout_text = ""
            stderr_text = ""
            actual_value = None
            duration_ms = 0
        else:
            stdout_bytes = base64.b64decode(observation.stdout_base64)
            stderr_bytes = base64.b64decode(observation.stderr_base64)
            stdout_text = stdout_bytes.decode("utf-8", errors="replace").replace("\x00", "\ufffd")
            stderr_text = stderr_bytes.decode("utf-8", errors="replace").replace("\x00", "\ufffd")
            actual_value = _json_value(stdout_text)
            duration_ms = observation.duration_ms
            if observation.process_status == "not_run":
                status = "skipped"
            elif observation.process_status == "timeout":
                status = "timeout"
            elif (
                observation.process_status == "exited"
                and observation.exit_code == 0
                and not observation.stdout_truncated
                and not observation.stderr_truncated
            ):
                status = (
                    "passed"
                    if normalize_comparison(
                        actual_value, test["expected_output_json"], test["comparison_rule"]
                    )
                    else "failed"
                )
            else:
                status = "error"

        is_public = test["visibility"] == "public"
        if is_public:
            public_stdout.append(stdout_text)
            public_stderr.append(stderr_text)
        maximum = min(test["weight"], 100_000)
        earned = maximum if status == "passed" else 0
        error_message = (
            (stderr_text[:2000] or f"Execution {status}")
            if is_public and status in {"error", "timeout"}
            else None
        )
        result_rows.append({
            "test_case_id": test["id"],
            "test_name": test["name"] if is_public else None,
            "status": status,
            "actual_output": actual_value if is_public else None,
            "expected_output": test["expected_output_json"] if is_public else None,
            "execution_time_ms": duration_ms,
            "earned_points": earned,
            "maximum_points": maximum,
            "error_message": error_message,
            "visibility": test["visibility"],
        })

    summary = score_test_results(result_rows)
    public_rows = [item for item in result_rows if item["visibility"] == "public"]
    candidate_summary = score_test_results(public_rows)
    candidate_score = normalize_task_score(
        candidate_summary["earned_points"],
        candidate_summary["maximum_points"],
        config["maximum_score"],
    )
    public_test_ids = {
        test["id"] for test in test_cases if test["visibility"] == "public"
    }
    public_observations = [
        case for case in receipt.case_observations
        if case.test_case_id in public_test_ids
    ]
    candidate_status = receipt.outcome
    if purpose == "task_submission" and receipt.outcome in {
        "failed", "timeout", "compilation_error", "runtime_error",
    }:
        candidate_status = "completed"
    public_exit_code = next(
        (case.exit_code for case in public_observations if case.exit_code not in (None, 0)),
        0 if public_observations and all(
            case.process_status == "exited" and case.exit_code == 0
            for case in public_observations
        ) else None,
    )
    public_duration_ms = (
        sum(case.duration_ms for case in public_observations)
        if public_observations
        else None
    )
    if public_duration_ms is not None and public_duration_ms > 300_000:
        public_duration_ms = None
    candidate_summary.update({
        "execution_status": candidate_status,
        "exit_code": public_exit_code,
        "duration_ms": public_duration_ms,
    })
    candidate_summary["deterministic_score"] = candidate_score
    observed_duration = sum(case.duration_ms for case in receipt.case_observations)
    result = ExecutionResult(
        run_id=receipt.run_id,
        workspace_id=receipt.workspace_id,
        task_id=receipt.task_id,
        status=candidate_status,
        stdout=_bounded_output(public_stdout),
        stderr=_bounded_output(public_stderr),
        exit_code=public_exit_code,
        duration_ms=public_duration_ms,
        timestamp=datetime.now(timezone.utc),
        test_summary=candidate_summary,
        test_results=[
            TestResultInput(
                test_case_id=item["test_case_id"],
                test_name=item["test_name"],
                status=item["status"],
                actual_output=item["actual_output"],
                expected_output=item["expected_output"],
                execution_time_ms=item["execution_time_ms"],
                earned_points=item["earned_points"],
                maximum_points=item["maximum_points"],
                error_message=item["error_message"],
            )
            for item in public_rows
        ],
    )
    cursor.execute(
        """INSERT INTO coding_execution_runs
           (id, workspace_id, submission_id, task_id, request_id,
            programming_language, status, stdout, stderr, exit_code, duration_ms,
            source_snapshot_hash, source_snapshot, test_summary,
            candidate_test_summary, candidate_stdout, candidate_stderr, result_version)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb,
                   %s::jsonb, %s::jsonb, %s, %s, %s)
           ON CONFLICT (request_id) DO NOTHING
           RETURNING id""",
        (
            request_id, row["id"], row["submission_id"], row["task_id"], request_id,
            programming_language,
            receipt.outcome, result.stdout, result.stderr, result.exit_code, result.duration_ms,
            source_hash, json.dumps(file_payload),
            json.dumps(summary), json.dumps(candidate_summary),
            result.stdout, result.stderr, result.result_version,
        ),
    )
    inserted = cursor.fetchone()
    if inserted is None:
        raise HTTPException(409, "Execution request already has a stored result")

    for item in result_rows:
        cursor.execute(
            """INSERT INTO coding_test_results
               (run_id, test_case_id, test_name, visibility, status,
                actual_output, expected_output, execution_time_ms,
                earned_points, maximum_points, error_message)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (run_id, test_case_id) DO NOTHING""",
            (
                request_id, item["test_case_id"], item["test_name"], item["visibility"],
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
    cursor.execute(
        "UPDATE coding_execution_runs SET test_summary = %s::jsonb WHERE id = %s",
        (json.dumps(summary), request_id),
    )
    if purpose == "task_submission" and result.status.value not in {
        "cancelled", "rejected", "unavailable",
    }:
        final_score = normalize_task_score(
            summary["earned_points"], summary["maximum_points"], config["maximum_score"]
        )
        review_pending = config.get("evaluation_mode") == "test_and_review"
        cursor.execute(
            """INSERT INTO coding_evaluation_evidence
               (submission_id, task_id, execution_run_id, source_snapshot_hash,
                test_summary, execution_metadata, rubric_version)
               VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)
               ON CONFLICT (submission_id, task_id, execution_run_id) DO NOTHING""",
            (
                row["submission_id"], row["task_id"], request_id, source_hash,
                json.dumps(summary),
                json.dumps({
                    "status": receipt.outcome,
                    "exit_code": result.exit_code,
                    "duration_ms": observed_duration,
                    "programming_language": programming_language,
                    "runtime": approved_runtime,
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
               VALUES (%s, %s, %s, NULL, %s, %s, %s, %s)
               ON CONFLICT (submission_id, task_id) DO UPDATE SET
                deterministic_score = EXCLUDED.deterministic_score,
                ai_score = NULL,
                final_score = EXCLUDED.final_score,
                evaluation_status = EXCLUDED.evaluation_status,
                rubric_version = EXCLUDED.rubric_version,
                evaluated_at = EXCLUDED.evaluated_at""",
            (
                row["submission_id"], row["task_id"], final_score,
                0 if review_pending else final_score,
                "ai_pending" if review_pending else "evaluated",
                config["rubric_version"],
                None if review_pending else datetime.now(timezone.utc),
            ),
        )
    receipt_state = "cancelled" if result.status.value == "cancelled" else "completed"
    cursor.execute(
        """UPDATE coding_execution_receipts
           SET state = %s, updated_at = CURRENT_TIMESTAMP
           WHERE request_id = %s AND state IN ('pending', 'cancelling')""",
        (receipt_state, request_id),
    )
    connection.commit()
    cursor.execute(
        "SELECT * FROM coding_execution_runs WHERE id = %s",
        (request_id,),
    )
    return _public_run_result(cursor, cursor.fetchone())


@router.post("/{workspace_id}/run")
def run_workspace(
    workspace_id: UUID,
    data: WorkspaceRunRequest,
    response: Response,
    user=Depends(candidate_user),
    execution=Depends(get_execution_service),
    wait: bool = True,
):
    with database() as (connection, cursor):
        row = owned(cursor, workspace_id, user["id"])
        result = execute_workspace(
            cursor, connection, row, data.files, execution, data.request_id, "preview", wait=wait
        )
        if result["status"] in {"queued", "running", "cancelling"}:
            response.status_code = 202
        return result


@router.post("/{workspace_id}/submit")
def submit_workspace(
    workspace_id: UUID,
    data: WorkspaceRunRequest,
    response: Response,
    user=Depends(candidate_user),
    execution=Depends(get_execution_service),
    wait: bool = True,
):
    with database() as (connection, cursor):
        row = owned(cursor, workspace_id, user["id"])
        execution_result = execute_workspace(
            cursor, connection, row, data.files, execution,
            data.request_id, "task_submission", wait=wait,
        )
        if execution_result["status"] in {"queued", "running", "cancelling"}:
            response.status_code = 202
        return {
            "submissionId": row["submission_id"],
            "status": "task_submitted",
            "run": execution_result,
        }


@router.delete("/{workspace_id}/runs/{run_id}", status_code=202)
def cancel_workspace_run(
    workspace_id: UUID,
    run_id: UUID,
    user=Depends(candidate_user),
    execution=Depends(get_execution_service),
):
    with database() as (connection, cursor):
        owned(cursor, workspace_id, user["id"])
        cursor.execute(
            """SELECT state, purpose FROM coding_execution_receipts
               WHERE request_id = %s AND workspace_id = %s FOR UPDATE""",
            (run_id, workspace_id),
        )
        receipt = cursor.fetchone()
        if receipt is None:
            raise HTTPException(404, "Execution run not found")
        if receipt["state"] in {"completed", "cancelled"}:
            return {"runId": str(run_id), "status": receipt["state"]}
        if receipt["purpose"] == "task_submission":
            raise HTTPException(409, "Accepted task grading cannot be cancelled by the candidate")
        if receipt["state"] == "failed":
            raise HTTPException(409, "Execution run is no longer active")
        cursor.execute(
            """UPDATE coding_execution_receipts SET state = 'cancelling',
               updated_at = CURRENT_TIMESTAMP
               WHERE request_id = %s AND state = 'pending'""",
            (run_id,),
        )
        connection.commit()
    try:
        result = execution.cancel(workspace_id, run_id)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        # The GET reconciler records a terminal cancelled receipt. Never admit
        # a missing job merely to cancel it.
        result = {"status": "cancelling"}
    return {"runId": str(run_id), "status": result["status"]}


@router.get("/{workspace_id}/runs/{run_id}")
def get_workspace_run(
    workspace_id: UUID,
    run_id: UUID,
    user=Depends(candidate_user),
    execution=Depends(get_execution_service),
):
    with database() as (connection, cursor):
        row = owned(cursor, workspace_id, user["id"])
        cursor.execute(
            """SELECT r.* FROM coding_execution_runs r
               WHERE r.id = %s AND r.workspace_id = %s""",
            (run_id, workspace_id),
        )
        run = cursor.fetchone()
        if run is not None:
            return _public_run_result(cursor, run)
        cursor.execute(
            "SELECT * FROM coding_execution_receipts WHERE request_id = %s AND workspace_id = %s",
            (run_id, workspace_id),
        )
        stored = cursor.fetchone()
        if stored is None:
            raise HTTPException(404, "Execution run not found")
        connection.commit()
        return _retrieve_execution(cursor, connection, row, stored, execution)


def _retrieve_execution(cursor, connection, row, stored, execution):
    payload, grading = stored["request_payload"], stored["grading_snapshot"]
    if not payload or not grading:
        raise HTTPException(409, "Legacy execution receipt cannot be safely recovered")
    if stored["state"] == "failed":
        return {**_pending_run(payload), "status": "unavailable"}
    try:
        observation = execution.observe(row["id"], payload)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        deadline = datetime.fromisoformat(payload["deadlineAt"].replace("Z", "+00:00"))
        if deadline > datetime.now(timezone.utc) or not getattr(exc, "cleanup_confirmed", False):
            # Admission may still be in flight. Missing metadata does not prove
            # cleanup; only the controller can confirm it after the deadline.
            return _pending_run(payload, "cancelling" if stored["state"] == "cancelling" else "queued")
        # Never replay candidate code implicitly after lost controller state.
        observation = ExecutionReceipt(
            contract_version=payload["contractVersion"], run_id=payload["runId"],
            workspace_id=payload["workspaceId"], task_id=payload["taskId"],
            source_snapshot_hash=payload["sourceSnapshotHash"],
            execution_state="finished", cleanup_state="complete",
            outcome="cancelled" if stored["state"] == "cancelling" else "unavailable",
            case_observations=[],
        )
    if isinstance(observation, ExecutionProgress) and stored["state"] == "cancelling":
        execution.cancel(row["id"], UUID(payload["runId"]))
        return _pending_run(payload, "cancelling")
    return _record_observation(cursor, connection, row, payload, grading, observation)
