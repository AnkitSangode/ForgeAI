from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ApprovalDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class ApprovalDecisionRequest(BaseModel):
    decision: ApprovalDecision


class ApprovalRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    approval_id: UUID
    task_id: UUID
    agent_run_id: UUID | None
    patch_sha256: str
    status: str
    approved_by: str | None
    decided_at: datetime | None
    consumed_at: datetime | None


class ReviewFindingRead(BaseModel):
    severity: str
    file_path: str
    description: str
    recommendation: str


class CodeChangeRead(BaseModel):
    file_path: str
    change_type: str
    unified_diff: str
    explanation: str


class TestEvidenceRead(BaseModel):
    command: str
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False


class ApprovalQueueItemRead(BaseModel):
    approval_id: UUID
    task_id: UUID
    agent_run_id: UUID | None = None
    patch_sha256: str
    status: str
    run_status: str | None = None
    execution_status: str | None = None
    execution_error: str | None = None
    sandbox_id: str | None = None
    approved_by: str | None = None
    created_at: datetime | None = None
    decided_at: datetime | None = None
    consumed_at: datetime | None = None
    task_title: str
    task_description: str
    repository_url: str
    review_decision: str | None = None
    review_summary: str | None = None
    findings: list[ReviewFindingRead] = Field(default_factory=list)
    strengths: list[str] = Field(default_factory=list)
    tests_to_run: list[str] = Field(default_factory=list)
    test_results: list[TestEvidenceRead] = Field(default_factory=list)
    changes: list[CodeChangeRead] = Field(default_factory=list)
    unified_diff: str = ""