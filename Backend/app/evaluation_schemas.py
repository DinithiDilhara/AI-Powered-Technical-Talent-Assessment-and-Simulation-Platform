from datetime import datetime
from enum import Enum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator


class TestCaseVisibility(str, Enum):
    public = "public"
    hidden = "hidden"


class ComparisonRule(str, Enum):
    exact = "exact"
    json_exact = "json_exact"
    whitespace_normalized = "whitespace_normalized"


class TestCaseCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    visibility: TestCaseVisibility
    input: JsonValue
    expected_output: JsonValue
    comparison_rule: ComparisonRule = ComparisonRule.exact
    weight: int = Field(default=1, ge=1, le=100000)
    timeout_seconds: int = Field(default=10, ge=1, le=300)
    order: int = Field(default=0, ge=0, le=10000)
    is_active: bool = True


class TestCaseUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    visibility: TestCaseVisibility | None = None
    input: JsonValue | None = None
    expected_output: JsonValue | None = None
    comparison_rule: ComparisonRule | None = None
    weight: int | None = Field(default=None, ge=1, le=100000)
    timeout_seconds: int | None = Field(default=None, ge=1, le=300)
    order: int | None = Field(default=None, ge=0, le=10000)
    is_active: bool | None = None

    @model_validator(mode="after")
    def validate_update_fields(self):
        if not self.model_fields_set:
            raise ValueError("At least one test-case field must be provided")
        return self


class TestCasePublic(BaseModel):
    id: int
    task_id: int
    name: str
    description: str | None
    visibility: Literal["public"]
    input: JsonValue
    expected_output: JsonValue
    comparison_rule: ComparisonRule
    weight: int
    timeout_seconds: int
    order: int
    is_active: bool


class TestCaseEmployer(TestCasePublic):
    visibility: TestCaseVisibility


class EvaluationMode(str, Enum):
    test_based = "test_based"
    test_and_review = "test_and_review"


class CodingTaskEvaluationConfigCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    programming_language: str = Field(min_length=1, max_length=50)
    runtime: str = Field(min_length=1, max_length=100)
    entry_point: str = Field(min_length=1, max_length=255)
    time_limit_seconds: int = Field(default=30, ge=1, le=300)
    memory_limit_mb: int = Field(default=256, ge=16, le=4096)
    maximum_score: int = Field(default=100, ge=1, le=100000)
    evaluation_mode: EvaluationMode = EvaluationMode.test_based
    rubric_version: str = Field(default="deterministic-v1", min_length=1, max_length=100)


class CodingTaskEvaluationConfigResponse(CodingTaskEvaluationConfigCreate):
    task_id: int
    updated_at: datetime


class StarterFileCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=160)
    content: str = Field(max_length=100000)
    order: int = Field(default=0, ge=0, le=10000)


class ExecutionStatus(str, Enum):
    completed = "completed"
    failed = "failed"
    timeout = "timeout"
    cancelled = "cancelled"
    compilation_error = "compilation_error"
    runtime_error = "runtime_error"
    rejected = "rejected"
    unavailable = "unavailable"


class TestResultStatus(str, Enum):
    passed = "passed"
    failed = "failed"
    skipped = "skipped"
    timeout = "timeout"
    error = "error"


class ExecutionFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=160)
    content: str = Field(max_length=100000)


class ExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: UUID
    task_id: int = Field(gt=0)
    file_snapshot: list[ExecutionFile] = Field(max_length=100)
    programming_language: str = Field(min_length=1, max_length=50)
    execution_mode: Literal["candidate_visible", "all"] = "all"
    request_id: UUID


class TestResultInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    test_case_id: int
    test_name: str | None = Field(default=None, max_length=255)
    status: TestResultStatus
    actual_output: JsonValue | str | None = None
    expected_output: JsonValue | str | None = None
    execution_time_ms: int = Field(default=0, ge=0, le=2_147_483_647)
    earned_points: int = Field(default=0, ge=0, le=100000)
    maximum_points: int = Field(default=0, ge=0, le=100000)
    error_message: str | None = Field(default=None, max_length=2000)


class ExecutionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: UUID
    workspace_id: UUID
    task_id: int = Field(gt=0)
    status: ExecutionStatus
    stdout: str = Field(default="", max_length=100000)
    stderr: str = Field(default="", max_length=100000)
    exit_code: int | None = Field(default=None, ge=-255, le=255)
    duration_ms: int | None = Field(default=None, ge=0, le=300000)
    timestamp: datetime
    test_summary: dict[str, JsonValue] = Field(default_factory=dict)
    test_results: list[TestResultInput] = Field(default_factory=list)
    result_version: str = "evaluation-result-v1"


class CodingEvaluationStatus(str, Enum):
    pending = "pending"
    evaluated = "evaluated"
    rejected = "rejected"
    ai_pending = "ai_pending"


class CodingEvaluation(BaseModel):
    submission_id: int
    task_id: int
    deterministic_score: int
    ai_score: int | None = None
    final_score: int
    evaluation_status: CodingEvaluationStatus
    rubric_version: str
    evaluated_at: datetime | None = None
