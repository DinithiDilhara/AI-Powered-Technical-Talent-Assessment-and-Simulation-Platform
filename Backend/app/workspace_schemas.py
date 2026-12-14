from datetime import datetime
import re
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator, model_validator


class WorkspaceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    assessment_id: int = Field(alias="assessmentId", gt=0)
    task_id: int = Field(alias="taskId", gt=0)


class WorkspaceDetails(BaseModel):
    workspaceId: UUID
    assessmentId: int
    taskId: int
    submissionId: int
    status: Literal["provisioning", "ready", "failed", "terminated", "expired"]
    createdAt: datetime
    expiresAt: datetime
    lastSeenAt: datetime
    task: dict
    files: list[dict]


class WorkspaceStatus(BaseModel):
    workspaceId: UUID
    status: Literal["provisioning", "ready", "failed", "terminated", "expired"]
    expiresAt: datetime
    lastSeenAt: datetime


class WorkspaceExecutionFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: StrictStr = Field(min_length=1, max_length=160)
    content: StrictStr = Field(max_length=100000)

    @field_validator("path")
    @classmethod
    def safe_relative_path(cls, value):
        reserved = {"con", "prn", "aux", "nul"} | {
            f"{prefix}{number}" for prefix in ("com", "lpt") for number in range(1, 10)
        }
        for part in value.split("/"):
            if (
                part in {"", ".", ".."}
                or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", part)
                or part.endswith(".")
                or part.split(".")[0].lower() in reserved
            ):
                raise ValueError("Source path must be a safe relative POSIX file path")
        return value

    @field_validator("content")
    @classmethod
    def bounded_utf8_source(cls, value):
        if "\x00" in value:
            raise ValueError("Source files must not contain NUL characters")
        if len(value.encode("utf-8")) > 100_000:
            raise ValueError("Source file exceeds the UTF-8 byte limit")
        return value


class WorkspaceRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    files: list[WorkspaceExecutionFile] = Field(default_factory=list, max_length=100)
    request_id: UUID = Field(default_factory=uuid4, alias="requestId")

    @model_validator(mode="after")
    def safe_source_tree(self):
        paths = {item.path.lower() for item in self.files}
        if len(paths) != len(self.files):
            raise ValueError("Source paths must be unique, including case")
        spellings = {}
        for item in self.files:
            parts = item.path.split("/")
            for index in range(1, len(parts) + 1):
                prefix = "/".join(parts[:index])
                previous = spellings.setdefault(prefix.lower(), prefix)
                if previous != prefix or (index < len(parts) and prefix.lower() in paths):
                    raise ValueError("Source file and directory paths conflict")
        if sum(len(item.content.encode("utf-8")) for item in self.files) > 1_000_000:
            raise ValueError("Source snapshot exceeds the UTF-8 byte limit")
        return self

    @field_validator("request_id")
    @classmethod
    def reject_nil_request_id(cls, value):
        if value.int == 0:
            raise ValueError("requestId must be a non-zero UUID")
        return value
