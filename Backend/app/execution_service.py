"""HTTP boundary to the separately deployed Docker execution service.

The service must implement idempotent PUT/DELETE by workspace UUID and enforce
expiresAt independently of API traffic. No candidate-controlled host or image
is accepted by this adapter.
"""
import base64
import binascii
import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.parse import urlencode

from fastapi import HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)
from app.workspace_schemas import WorkspaceRunRequest

MAX_CASE_OUTPUT_BYTES = 16_384
MAX_TOTAL_CAPTURED_BYTES = 262_144
MAX_EXECUTION_RESPONSE_BYTES = 2_000_000
_MAX_BASE64_OUTPUT_CHARS = 4 * ((MAX_CASE_OUTPUT_BYTES + 2) // 3)


class ExecutionCaseObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    test_case_id: StrictInt = Field(gt=0)
    process_status: Literal[
        "exited", "compilation_error", "runtime_error", "timeout",
        "memory_limit", "process_limit", "output_limit", "not_run",
    ]
    exit_code: StrictInt | None = Field(default=None, ge=-255, le=255)
    duration_ms: StrictInt = Field(ge=0, le=2_147_483_647)
    stdout_base64: StrictStr = Field(default="", max_length=_MAX_BASE64_OUTPUT_CHARS)
    stderr_base64: StrictStr = Field(default="", max_length=_MAX_BASE64_OUTPUT_CHARS)
    stdout_truncated: StrictBool = False
    stderr_truncated: StrictBool = False

    @field_validator("stdout_base64", "stderr_base64")
    @classmethod
    def bounded_canonical_base64(cls, value):
        try:
            decoded = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("Execution output must use canonical base64") from None
        if (
            len(decoded) > MAX_CASE_OUTPUT_BYTES
            or base64.b64encode(decoded).decode("ascii") != value
        ):
            raise ValueError("Execution output exceeds its byte limit")
        return value

    @model_validator(mode="after")
    def coherent_process_state(self):
        if self.process_status == "exited" and self.exit_code is None:
            raise ValueError("Exited process requires an exit code")
        if self.process_status == "exited" and (
            self.stdout_truncated or self.stderr_truncated
        ):
            raise ValueError("Limited output cannot be reported as a complete exit")
        if self.process_status == "not_run" and (
            self.exit_code is not None
            or self.duration_ms != 0
            or self.stdout_base64
            or self.stderr_base64
            or self.stdout_truncated
            or self.stderr_truncated
        ):
            raise ValueError("Unexecuted case cannot contain process evidence")
        return self


class ExecutionReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    contract_version: Literal["talentforge-execution-v2"]
    run_id: UUID
    workspace_id: UUID
    task_id: StrictInt = Field(gt=0)
    source_snapshot_hash: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    execution_state: Literal["finished"]
    cleanup_state: Literal["complete"]
    outcome: Literal[
        "completed", "failed", "compilation_error", "runtime_error",
        "timeout", "cancelled", "rejected", "unavailable",
    ]
    case_observations: list[ExecutionCaseObservation] = Field(max_length=50)

    @model_validator(mode="after")
    def unique_case_ids(self):
        case_ids = [case.test_case_id for case in self.case_observations]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("Execution receipt contains duplicate test cases")
        captured_bytes = sum(
            len(base64.b64decode(output))
            for case in self.case_observations
            for output in (case.stdout_base64, case.stderr_base64)
        )
        if captured_bytes > MAX_TOTAL_CAPTURED_BYTES:
            raise ValueError("Execution receipt exceeds the aggregate output limit")
        return self

    def validate_for(self, workspace_id: UUID, payload: dict):
        if (
            self.run_id != UUID(payload["runId"])
            or self.workspace_id != workspace_id
            or self.workspace_id != UUID(payload["workspaceId"])
            or self.task_id != payload["taskId"]
            or self.source_snapshot_hash != payload["sourceSnapshotHash"]
        ):
            raise ValueError("Execution receipt identity does not match the request")
        requested = {test["testCaseId"] for test in payload["tests"]}
        received = {case.test_case_id for case in self.case_observations}
        if not received <= requested:
            raise ValueError("Execution receipt contains an unknown test case")
        if self.outcome not in {"cancelled", "rejected", "unavailable"} and received != requested:
            raise ValueError("Execution receipt is missing test cases")
        return self


class ExecutionProgress(ExecutionReceipt):
    """Private pending observation; it contains no candidate grading evidence."""

    execution_state: Literal["queued", "running", "stopping"]
    cleanup_state: Literal["pending", "complete", "blocked"]
    outcome: None = None

    @model_validator(mode="after")
    def no_terminal_evidence(self):
        if self.case_observations:
            raise ValueError("Pending execution cannot publish evidence")
        return self

    def validate_for(self, workspace_id, payload):
        if (
            self.run_id != UUID(payload["runId"])
            or self.workspace_id != workspace_id
            or self.workspace_id != UUID(payload["workspaceId"])
            or self.task_id != payload["taskId"]
            or self.source_snapshot_hash != payload["sourceSnapshotHash"]
        ):
            raise ValueError("Execution observation identity does not match the request")
        return self


class MissingExecution(HTTPException):
    def __init__(self, *, cleanup_confirmed=False):
        super().__init__(404, "Execution run was not found")
        self.cleanup_confirmed = cleanup_confirmed


def _parse_observation(raw, workspace_id, payload):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate execution response key")
            result[key] = value
        return result

    data = json.loads(raw, object_pairs_hook=unique_pairs)
    model = ExecutionReceipt if data.get("execution_state") == "finished" else ExecutionProgress
    return model.model_validate(data).validate_for(workspace_id, payload)


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ExecutionService:
    def request(self, method, workspace_id, body=None):
        base = os.getenv("EXECUTION_SERVICE_URL", "").rstrip("/")
        if not base:
            raise HTTPException(503, "Docker execution service is not configured")
        headers = {"Content-Type": "application/json"}
        token = os.getenv("EXECUTION_SERVICE_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = Request(f"{base}/workspaces/{workspace_id}",
                          data=json.dumps(body).encode() if body is not None else None,
                          headers=headers, method=method)
        try:
            with build_opener(NoRedirects()).open(request, timeout=10) as response:
                if method == "DELETE":
                    return None
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise ValueError("Oversized execution response")
                result = json.loads(raw)
                if not isinstance(result, dict) or result.get("status") not in (
                    "provisioning", "ready", "failed", "terminated", "expired"
                ):
                    raise ValueError("Invalid execution status")
                return result
        except HTTPError as exc:
            if method == "DELETE" and exc.code == 404:
                return None
            raise HTTPException(502, "Docker execution service rejected the request") from exc
        except (TimeoutError, URLError) as exc:
            raise HTTPException(503, "Docker execution service is unavailable; retry the request") from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(502, "Invalid Docker execution service response") from exc

    def create(self, workspace_id, payload):
        return self.request("PUT", workspace_id, payload)

    def status(self, workspace_id):
        return self.request("GET", workspace_id)

    def terminate(self, workspace_id):
        return self.request("DELETE", workspace_id)

    def execute(self, workspace_id, payload, *, wait=True):
        _validate_execute_payload(workspace_id, payload)
        base = os.getenv("EXECUTION_SERVICE_URL", "").rstrip("/")
        if not base:
            raise HTTPException(503, "Docker execution service is not configured")
        token = os.getenv("EXECUTION_SERVICE_TOKEN")
        if not token or len(token) < 32:
            raise HTTPException(503, "Docker execution service authentication is not configured")
        headers = {"Content-Type": "application/json"}
        headers["Authorization"] = f"Bearer {token}"
        if not wait:
            headers["Prefer"] = "respond-async"
        request = Request(
            f"{base}/workspaces/{workspace_id}/execute",
            data=json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        timeout = min(315, max(30, int(payload["timeLimitSeconds"]) + 15))
        try:
            with build_opener(NoRedirects()).open(request, timeout=timeout) as response:
                raw = response.read(MAX_EXECUTION_RESPONSE_BYTES + 1)
                if len(raw) > MAX_EXECUTION_RESPONSE_BYTES:
                    raise ValueError("Oversized execution response")
                return _parse_observation(raw, workspace_id, payload)
        except HTTPError as exc:
            if exc.code in (404, 405):
                raise HTTPException(
                    501,
                    "Candidate execution is disabled or unavailable pending host verification",
                ) from exc
            if exc.code == 409:
                raise HTTPException(409, "Execution request conflicts with an existing run") from exc
            if exc.code == 422:
                raise HTTPException(422, "Execution request was rejected by the execution service") from exc
            if exc.code == 503:
                raise HTTPException(503, "Docker execution service is unavailable") from exc
            raise HTTPException(502, "Docker execution service rejected the request") from exc
        except (TimeoutError, URLError) as exc:
            raise HTTPException(503, "Docker execution service is unavailable; retry the request") from exc
        except (ValidationError, ValueError, KeyError, TypeError, AttributeError, RecursionError, OSError) as exc:
            raise HTTPException(502, "Invalid Docker execution response") from exc

    def observe(self, workspace_id, payload):
        _validate_execute_payload(workspace_id, payload)
        base = os.getenv("EXECUTION_SERVICE_URL", "").rstrip("/")
        token = os.getenv("EXECUTION_SERVICE_TOKEN", "")
        if not base or len(token) < 32:
            raise HTTPException(503, "Docker execution service is not configured")
        request = Request(
            f"{base}/workspaces/{workspace_id}/runs/{payload['runId']}?{urlencode({'deadlineAt': payload['deadlineAt']})}",
            headers={"Authorization": f"Bearer {token}"}, method="GET",
        )
        try:
            with build_opener(NoRedirects()).open(request, timeout=10) as response:
                raw = response.read(MAX_EXECUTION_RESPONSE_BYTES + 1)
                if len(raw) > MAX_EXECUTION_RESPONSE_BYTES:
                    raise ValueError("Oversized execution response")
                return _parse_observation(raw, workspace_id, payload)
        except HTTPError as exc:
            if exc.code == 404:
                raise MissingExecution(cleanup_confirmed=bool(
                    exc.headers and exc.headers.get("X-TalentForge-Cleanup") == "complete"
                )) from exc
            raise HTTPException(503, "Execution result is temporarily unavailable") from exc
        except (TimeoutError, URLError, OSError) as exc:
            raise HTTPException(503, "Execution result is temporarily unavailable") from exc
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise HTTPException(502, "Invalid Docker execution response") from exc

    def cancel(self, workspace_id, run_id):
        try:
            workspace_id = _canonical_uuid(workspace_id)
            run_id = _canonical_uuid(run_id)
        except (ValueError, TypeError):
            raise HTTPException(422, "Invalid execution cancellation identity") from None
        base = os.getenv("EXECUTION_SERVICE_URL", "").rstrip("/")
        if not base:
            raise HTTPException(503, "Docker execution service is not configured")
        token = os.getenv("EXECUTION_SERVICE_TOKEN")
        if not token or len(token) < 32:
            raise HTTPException(503, "Docker execution service authentication is not configured")
        request = Request(
            f"{base}/workspaces/{workspace_id}/runs/{run_id}",
            headers={"Authorization": f"Bearer {token}"},
            method="DELETE",
        )
        try:
            with build_opener(NoRedirects()).open(request, timeout=10) as response:
                raw = response.read(16_385)
                if len(raw) > 16_384:
                    raise ValueError("Oversized cancellation response")
                result = json.loads(raw)
                if not isinstance(result, dict) or result.get("status") not in {
                    "cancelling", "cancelled", "completed",
                }:
                    raise ValueError("Invalid cancellation response")
                return result
        except HTTPError as exc:
            if exc.code == 404:
                raise HTTPException(404, "Execution run was not found") from exc
            if exc.code == 409:
                raise HTTPException(409, "Execution run cannot be cancelled") from exc
            if exc.code == 503:
                raise HTTPException(503, "Docker execution service is unavailable") from exc
            raise HTTPException(502, "Docker execution service rejected the cancellation") from exc
        except (TimeoutError, URLError) as exc:
            raise HTTPException(503, "Docker execution service is unavailable; retry cancellation") from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(502, "Invalid Docker cancellation response") from exc


def get_execution_service():
    return ExecutionService()


def _canonical_uuid(value):
    if not isinstance(value, (str, UUID)):
        raise ValueError("Invalid UUID")
    parsed = UUID(str(value))
    if not parsed.int or str(parsed) != str(value):
        raise ValueError("Non-canonical UUID")
    return parsed


def _validate_execute_payload(workspace_id, payload):
    try:
        expected_workspace = _canonical_uuid(workspace_id)
        run_id = _canonical_uuid(payload["runId"])
        request_id = _canonical_uuid(payload["requestId"])
        body_workspace = _canonical_uuid(payload["workspaceId"])
        if run_id != request_id or body_workspace != expected_workspace:
            raise ValueError("Execution identity mismatch")
        if payload["contractVersion"] != "talentforge-execution-v2":
            raise ValueError("Unsupported contract")
        if any(
            type(payload[field]) is not int or payload[field] <= 0
            for field in ("assessmentId", "taskId", "submissionId")
        ):
            raise ValueError("Invalid execution scope")
        if payload["runtimePolicyVersion"] != "runtime-policy-v1":
            raise ValueError("Unsupported runtime policy")
        accepted_at = datetime.fromisoformat(payload["acceptedAt"].replace("Z", "+00:00"))
        deadline_at = datetime.fromisoformat(payload["deadlineAt"].replace("Z", "+00:00"))
        time_limit = payload["timeLimitSeconds"]
        # The service checks its durable receipt cache before admitting new work.
        if (
            accepted_at.tzinfo is None
            or accepted_at.utcoffset() != timezone.utc.utcoffset(accepted_at)
            or deadline_at.tzinfo is None
            or deadline_at.utcoffset() != timezone.utc.utcoffset(deadline_at)
            or type(time_limit) is not int
            or not 1 <= time_limit <= 300
            or not 0 < (deadline_at - accepted_at).total_seconds() <= time_limit
            or accepted_at > datetime.now(timezone.utc)
        ):
            raise ValueError("Invalid execution deadline")
        if payload["runtime"] not in {"python-3.12", "node-22"}:
            raise ValueError("Unsupported runtime")
        expected_language = {
            "python-3.12": "python",
            "node-22": "javascript",
        }[payload["runtime"]]
        if payload["programmingLanguage"] != expected_language:
            raise ValueError("Runtime language mismatch")
        if payload["memoryLimitMb"] != 256:
            raise ValueError("Unsupported memory profile")
        purpose_mode = {
            "preview": "candidate_visible",
            "task_submission": "all",
        }
        purpose = payload["purpose"]
        if purpose not in purpose_mode or payload["executionMode"] != purpose_mode[purpose]:
            raise ValueError("Execution purpose mismatch")
        files = payload["files"]
        if not isinstance(files, list) or not 1 <= len(files) <= 100:
            raise ValueError("Invalid source snapshot")
        if payload["entryPoint"] not in {file["path"] for file in files}:
            raise ValueError("Entrypoint is missing from source snapshot")
        WorkspaceRunRequest.model_validate({"files": files, "requestId": str(run_id)})
        extensions = (".py",) if expected_language == "python" else (".js", ".mjs", ".cjs")
        if not payload["entryPoint"].endswith(extensions):
            raise ValueError("Entrypoint does not match runtime")
        _canonical_uuid(payload["testManifestVersion"])
        canonical_files = sorted(files, key=lambda item: item["path"])
        computed_hash = hashlib.sha256(
            json.dumps(
                canonical_files,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        if computed_hash != payload["sourceSnapshotHash"]:
            raise ValueError("Source snapshot hash mismatch")
        tests = payload["tests"]
        test_ids = [test["testCaseId"] for test in tests]
        if (
            not 1 <= len(test_ids) <= 50
            or any(type(test_id) is not int or test_id <= 0 for test_id in test_ids)
            or len(test_ids) != len(set(test_ids))
        ):
            raise ValueError("Invalid test identities")
        if purpose == "preview" and any(test["visibility"] != "public" for test in tests):
            raise ValueError("Preview cannot contain private cases")
    except (KeyError, TypeError, ValueError, AttributeError):
        raise HTTPException(422, "Invalid v2 execution request") from None
