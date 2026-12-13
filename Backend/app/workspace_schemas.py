from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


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
