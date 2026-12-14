"""Private v2 wire validation for the gated execution HTTP operation.

The handler uses parse_execute_request rather than FastAPI's automatic model
errors so candidate source and hidden inputs never appear in validation errors.
This module itself has no Docker, filesystem, worker, or API side effects.
"""
import base64
import binascii
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field,
    StrictBool, StrictInt, StrictStr, ValidationError, field_validator,
    model_validator,
)

from .runtime_policy import (
    CONTRACT_VERSION, DEFAULT_LIMITS, RUNTIME_POLICY_VERSION,
    get_runtime_spec, validate_entrypoint,
)

MAX_JSON_DEPTH = 32
MAX_JSON_NODES = 10_000
_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")
_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|\Z)", re.I)
_UTC_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)\Z", re.ASCII)
Hash = Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")]
PositiveInt = Annotated[StrictInt, Field(gt=0)]


class ContractError(ValueError):
    """Safe boundary error. Details intentionally exclude supplied values."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _utf8_size(value: str) -> int:
    try:
        return len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValueError("Text must contain valid Unicode scalar values") from None


def validate_path(path: str) -> str:
    """Reject aliases rather than normalizing an unsafe path into a safe one."""
    if not isinstance(path, str) or not 1 <= len(path) <= 160:
        raise ValueError("Invalid source path")
    for segment in path.split("/"):
        if not _SEGMENT.fullmatch(segment) or segment.endswith(".") or _RESERVED.match(segment):
            raise ValueError("Invalid source path")
    return path


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError("Non-finite JSON value")


def _check_structure(text: str):
    # Enforce nesting/token bounds before json.loads allocates a large tree.
    depth = tokens = 0
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            tokens += 1
            if depth > MAX_JSON_DEPTH:
                raise ValueError("JSON nesting limit exceeded")
        elif char in "]}":
            depth -= 1
        elif char in ",:":
            tokens += 1
        if tokens > MAX_JSON_NODES:
            raise ValueError("JSON complexity limit exceeded")


def _strict_json(text: str):
    _check_structure(text)
    result = json.loads(text, object_pairs_hook=_pairs, parse_constant=_invalid_constant)
    pending = [result]
    nodes = 0
    while pending:
        value = pending.pop()
        nodes += 1
        if nodes > MAX_JSON_NODES:
            raise ValueError("JSON complexity limit exceeded")
        if isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, str):
            _utf8_size(value)
        elif isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Non-finite JSON value")
    return result


def decode_body(body: bytes, *, limit: int, content_type="application/json", content_encoding=None):
    """Call after a streaming HTTP reader has also enforced the byte limit."""
    if not isinstance(body, bytes) or len(body) > limit:
        raise ContractError("BODY_TOO_LARGE", "Request body exceeds the permitted size")
    if content_encoding is not None and (
        not isinstance(content_encoding, str) or content_encoding.strip().lower() not in ("", "identity")
    ):
        raise ContractError("UNSUPPORTED_ENCODING", "Compressed request bodies are not supported")
    if not isinstance(content_type, str):
        raise ContractError("UNSUPPORTED_MEDIA_TYPE", "Expected UTF-8 application/json")
    parts = [part.strip().lower() for part in content_type.split(";")]
    if parts[0] != "application/json" or any(
        part not in ('charset=utf-8', 'charset="utf-8"') for part in parts[1:]
    ):
        raise ContractError("UNSUPPORTED_MEDIA_TYPE", "Expected UTF-8 application/json")
    try:
        return _strict_json(body.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ContractError("INVALID_JSON", "Body must be bounded, strict UTF-8 JSON") from None


def _uuid(value):
    if isinstance(value, UUID):
        parsed = value
    elif isinstance(value, str):
        parsed = UUID(value)
        if str(parsed) != value:
            raise ValueError("UUID must use canonical lowercase form")
    else:
        raise ValueError("UUID must be a canonical string")
    if not parsed.int:
        raise ValueError("UUID must not be nil")
    return parsed


def _datetime(value):
    if not isinstance(value, datetime) and (not isinstance(value, str) or not _UTC_TIMESTAMP.fullmatch(value)):
        raise ValueError("Timestamp must be an aware ISO timestamp")
    return value


WireUUID = Annotated[UUID, BeforeValidator(_uuid)]
WireTime = Annotated[AwareDatetime, BeforeValidator(_datetime)]


class WireModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class SourceFile(WireModel):
    path: StrictStr
    content: StrictStr

    _path = field_validator("path")(validate_path)

    @field_validator("content")
    @classmethod
    def content_size(cls, value):
        if "\x00" in value:
            raise ValueError("Source files must not contain NUL characters")
        if _utf8_size(value) > DEFAULT_LIMITS.per_file_utf8_bytes:
            raise ValueError("Source file exceeds the byte limit")
        return value


def validate_snapshot(files: tuple[SourceFile, ...]):
    if not 1 <= len(files) <= DEFAULT_LIMITS.source_files:
        raise ValueError("Invalid source file count")
    full_paths = set()
    prefixes = {}
    total = 0
    for file in files:
        folded = file.path.lower()
        if folded in full_paths:
            raise ValueError("Duplicate source path")
        full_paths.add(folded)
        parts = file.path.split("/")
        for length in range(1, len(parts) + 1):
            prefix = "/".join(parts[:length])
            previous = prefixes.setdefault(prefix.lower(), prefix)
            if previous != prefix:
                raise ValueError("Conflicting source path casing")
        total += _utf8_size(file.content)
    for path in full_paths:
        parts = path.split("/")
        if any("/".join(parts[:length]) in full_paths for length in range(1, len(parts))):
            raise ValueError("Source file conflicts with a directory")
    if total > DEFAULT_LIMITS.source_utf8_bytes:
        raise ValueError("Source snapshot exceeds the byte limit")


def source_hash(files: tuple[SourceFile, ...]) -> str:
    validate_snapshot(files)
    canonical = [{"path": file.path, "content": file.content} for file in sorted(files, key=lambda f: f.path)]
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class TestInput(WireModel):
    test_case_id: PositiveInt = Field(alias="testCaseId")
    visibility: Literal["public", "hidden"]
    stdin: StrictStr
    timeout_seconds: Annotated[StrictInt, Field(ge=1, le=DEFAULT_LIMITS.max_run_seconds)] = Field(alias="timeoutSeconds")

    @field_validator("stdin")
    @classmethod
    def stdin_json(cls, value):
        if _utf8_size(value) > DEFAULT_LIMITS.stdin_case_bytes or not value.endswith("\n"):
            raise ValueError("Invalid stdin size or framing")
        try:
            _strict_json(value)
        except (ValueError, RecursionError):
            raise ValueError("Stdin must contain one bounded strict JSON value") from None
        return value


class ExecuteRequest(WireModel):
    contract_version: Literal[CONTRACT_VERSION] = Field(alias="contractVersion")
    run_id: WireUUID = Field(alias="runId")
    request_id: WireUUID = Field(alias="requestId")
    workspace_id: WireUUID = Field(alias="workspaceId")
    assessment_id: PositiveInt = Field(alias="assessmentId")
    task_id: PositiveInt = Field(alias="taskId")
    submission_id: PositiveInt = Field(alias="submissionId")
    purpose: Literal["preview", "task_submission"]
    accepted_at: WireTime = Field(alias="acceptedAt")
    deadline_at: WireTime = Field(alias="deadlineAt")
    source_snapshot_hash: Hash = Field(alias="sourceSnapshotHash")
    files: Annotated[tuple[SourceFile, ...], Field(min_length=1, max_length=DEFAULT_LIMITS.source_files)]
    programming_language: Literal["python", "javascript"] = Field(alias="programmingLanguage")
    runtime: Literal["python-3.12", "node-22"]
    runtime_policy_version: Literal[RUNTIME_POLICY_VERSION] = Field(alias="runtimePolicyVersion")
    entry_point: StrictStr = Field(alias="entryPoint")
    time_limit_seconds: Annotated[StrictInt, Field(ge=1, le=DEFAULT_LIMITS.max_run_seconds)] = Field(alias="timeLimitSeconds")
    memory_limit_mb: StrictInt = Field(alias="memoryLimitMb")
    execution_mode: Literal["candidate_visible", "all"] = Field(alias="executionMode")
    test_manifest_version: WireUUID = Field(alias="testManifestVersion")
    tests: Annotated[tuple[TestInput, ...], Field(min_length=1, max_length=DEFAULT_LIMITS.tests)]

    @field_validator("accepted_at", "deadline_at")
    @classmethod
    def utc_only(cls, value):
        if value.utcoffset().total_seconds() != 0:
            raise ValueError("Timestamps must use UTC")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def validate_request(self):
        if self.run_id != self.request_id:
            raise ValueError("Run and request identities must match")
        if self.memory_limit_mb != DEFAULT_LIMITS.memory_limit_mb:
            raise ValueError("Unsupported memory profile")
        budget = (self.deadline_at - self.accepted_at).total_seconds()
        if not 0 < budget <= self.time_limit_seconds:
            raise ValueError("Deadline exceeds the run budget")
        spec = get_runtime_spec(self.runtime)
        if spec.language != self.programming_language:
            raise ValueError("Language and runtime do not match")
        validate_path(self.entry_point)
        validate_entrypoint(spec, self.entry_point)
        validate_snapshot(self.files)
        if self.entry_point not in {file.path for file in self.files}:
            raise ValueError("Entrypoint must exist in source snapshot")
        if self.source_snapshot_hash != source_hash(self.files):
            raise ValueError("Source snapshot hash does not match")
        ids = [test.test_case_id for test in self.tests]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate test identities")
        if sum(_utf8_size(test.stdin) for test in self.tests) > DEFAULT_LIMITS.stdin_total_bytes:
            raise ValueError("Aggregate stdin exceeds the byte limit")
        if self.purpose == "preview":
            if self.execution_mode != "candidate_visible" or any(test.visibility != "public" for test in self.tests):
                raise ValueError("Preview may execute public cases only")
        elif self.execution_mode != "all":
            raise ValueError("Task submission requires all-test mode")
        return self

    def validate_admission(self, *, workspace_id: UUID, now: datetime, workspace_expires_at: datetime | None = None):
        """Explicit trusted context: parsing does not grant execution authority."""
        if self.workspace_id != workspace_id:
            raise ContractError("WORKSPACE_MISMATCH", "Workspace identity does not match")
        if now.tzinfo is None or now.utcoffset() is None:
            raise ContractError("INVALID_CLOCK", "An aware trusted clock is required")
        if self.accepted_at > now or self.deadline_at <= now:
            raise ContractError("INVALID_DEADLINE", "Job acceptance or deadline is not admissible")
        if self.purpose == "preview":
            if workspace_expires_at is None or workspace_expires_at.tzinfo is None or workspace_expires_at.utcoffset() is None:
                raise ContractError("LEASE_REQUIRED", "Preview requires an aware workspace deadline")
            if self.deadline_at > workspace_expires_at:
                raise ContractError("LEASE_EXCEEDED", "Preview exceeds its workspace deadline")

    def fingerprint(self) -> str:
        payload = self.model_dump(mode="json", by_alias=True)
        payload["files"] = sorted(payload["files"], key=lambda file: file["path"])
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_execute_request(body: bytes, *, content_type="application/json", content_encoding=None) -> ExecuteRequest:
    data = decode_body(body, limit=DEFAULT_LIMITS.internal_body_bytes,
                       content_type=content_type, content_encoding=content_encoding)
    try:
        return ExecuteRequest.model_validate(data)
    except (ValidationError, ValueError):
        raise ContractError("INVALID_EXECUTION_REQUEST", "Execution request does not satisfy the v2 contract") from None


class CaseObservation(WireModel):
    test_case_id: PositiveInt
    process_status: Literal["exited", "compilation_error", "runtime_error", "timeout", "memory_limit", "process_limit", "output_limit", "not_run"]
    exit_code: Annotated[StrictInt, Field(ge=-255, le=255)] | None = None
    # Actual elapsed evidence must not be clamped to a requested deadline: kill
    # and scheduling latency can exceed it. This field never grants more time.
    duration_ms: Annotated[StrictInt, Field(ge=0, le=2_147_483_647)]
    stdout_base64: StrictStr = ""
    stderr_base64: StrictStr = ""
    stdout_truncated: StrictBool = False
    stderr_truncated: StrictBool = False

    @field_validator("stdout_base64", "stderr_base64")
    @classmethod
    def bounded_bytes(cls, value, info):
        # Bound before decoding; output remains bytes, not executable test data.
        limit = DEFAULT_LIMITS.stdout_case_bytes if info.field_name == "stdout_base64" else DEFAULT_LIMITS.stderr_case_bytes
        if len(value) > 4 * ((limit + 2) // 3):
            raise ValueError("Encoded output exceeds the limit")
        try:
            decoded = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("Output must use canonical base64") from None
        if len(decoded) > limit or base64.b64encode(decoded).decode("ascii") != value:
            raise ValueError("Output exceeds its limit or is not canonical base64")
        return value

    @model_validator(mode="after")
    def coherent_process_state(self):
        if self.process_status == "exited" and self.exit_code is None:
            raise ValueError("Exited process requires an exit code")
        if self.process_status == "exited" and (self.stdout_truncated or self.stderr_truncated):
            raise ValueError("Limited output cannot be reported as a complete exit")
        if self.process_status == "not_run" and (
            self.exit_code is not None or self.duration_ms != 0 or self.stdout_base64
            or self.stderr_base64 or self.stdout_truncated or self.stderr_truncated
        ):
            raise ValueError("Unexecuted case cannot contain process evidence")
        return self


class RunObservation(WireModel):
    """PRIVATE process evidence. Never serialize this model to candidate APIs."""
    contract_version: Literal[CONTRACT_VERSION]
    run_id: WireUUID
    workspace_id: WireUUID
    task_id: PositiveInt
    source_snapshot_hash: Hash
    execution_state: Literal["queued", "running", "stopping", "finished"]
    cleanup_state: Literal["pending", "complete", "blocked"]
    outcome: Literal["completed", "failed", "compilation_error", "runtime_error", "timeout", "cancelled", "rejected", "unavailable"] | None = None
    case_observations: Annotated[tuple[CaseObservation, ...], Field(max_length=DEFAULT_LIMITS.tests)] = ()

    @model_validator(mode="after")
    def validate_observation(self):
        if self.execution_state == "finished":
            if self.cleanup_state != "complete" or self.outcome is None:
                raise ValueError("Finished execution requires confirmed cleanup and an outcome")
        elif self.outcome is not None or self.case_observations:
            raise ValueError("Pending execution cannot publish terminal evidence")
        ids = [case.test_case_id for case in self.case_observations]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate observation identities")
        total = sum(len(base64.b64decode(value)) for case in self.case_observations
                    for value in (case.stdout_base64, case.stderr_base64))
        if total > DEFAULT_LIMITS.captured_total_bytes:
            raise ValueError("Aggregate output exceeds its limit")
        return self

    def validate_for(self, request: ExecuteRequest):
        if (self.run_id, self.workspace_id, self.task_id, self.source_snapshot_hash) != (
            request.run_id, request.workspace_id, request.task_id, request.source_snapshot_hash
        ):
            raise ContractError("OBSERVATION_MISMATCH", "Execution identity does not match")
        if self.execution_state == "finished" and self.outcome not in {"unavailable", "rejected", "cancelled"}:
            if {case.test_case_id for case in self.case_observations} != {test.test_case_id for test in request.tests}:
                raise ContractError("OBSERVATION_MISMATCH", "Execution cases do not match")
        elif any(case.test_case_id not in {test.test_case_id for test in request.tests} for case in self.case_observations):
            raise ContractError("OBSERVATION_MISMATCH", "Execution cases do not match")


def parse_run_observation(body: bytes) -> RunObservation:
    data = decode_body(body, limit=DEFAULT_LIMITS.internal_response_bytes)
    try:
        return RunObservation.model_validate(data)
    except (ValidationError, ValueError):
        raise ContractError("INVALID_EXECUTION_OBSERVATION", "Execution observation does not satisfy the v2 contract") from None
