from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from langgraph.types import Command
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from forgeai.api.dependencies.authorization import require_reviewer
from forgeai.api.schemas.approval import (
    ApprovalDecision,
    ApprovalDecisionRequest,
    ApprovalQueueItemRead,
    ApprovalRead,
    CodeChangeRead,
    ReviewFindingRead,
    TestEvidenceRead,
)
from forgeai.application.agent_run_service import (
    AgentRunNotFoundError,
    AgentRunService,
    AgentRunStatus,
    InvalidAgentRunTransitionError,
)
from forgeai.application.patch_approval_service import (
    ApprovalAlreadyDecidedError,
    PatchApprovalNotFoundError,
    PatchApprovalService,
    PatchApprovalStateError,
)
from forgeai.infrastructure.models.user import User
from forgeai.infrastructure.repositories.agent_run_repository import (
    SQLAlchemyAgentRunRepository,
)
from forgeai.infrastructure.repositories.patch_approval_repository import (
    SQLAlchemyPatchApprovalRepository,
)
from forgeai.infrastructure.session import get_db

router = APIRouter(
    prefix="/api/v1/approvals",
    tags=["approvals"],
)


def get_patch_approval_service(
    db: Annotated[Session, Depends(get_db)],
) -> PatchApprovalService:
    return PatchApprovalService(
        session=db,
        approval_repository=SQLAlchemyPatchApprovalRepository(db),
        agent_run_repository=SQLAlchemyAgentRunRepository(db),
    )


async def _is_graph_interrupted(graph: Any, config: dict) -> bool:
    """Return True only when this checkpoint has a pending LangGraph interrupt."""
    snapshot = await graph.aget_state(config)
    return any(task.interrupts for task in snapshot.tasks)


def _approval_read(approval) -> ApprovalRead:
    return ApprovalRead(
        approval_id=approval.approval_id,
        task_id=approval.task_id,
        agent_run_id=approval.agent_run_id,
        patch_sha256=approval.patch_sha256,
        status=approval.status.value,
        approved_by=approval.approved_by,
        decided_at=approval.decided_at,
        consumed_at=approval.consumed_at,
    )


def _as_dict(value: Any) -> dict[str, Any] | None:
    if isinstance(value, BaseModel):
        return value.model_dump()
    if isinstance(value, dict):
        return value
    return None


def _extract_checkpoint_review_data(snapshot: Any) -> dict[str, Any]:
    """Extract review findings, summary, code changes, and diff from state."""
    values = getattr(snapshot, "values", None)
    state: dict[str, Any] = values if isinstance(values, dict) else {}

    interrupt_payload: dict[str, Any] = {}
    for task in getattr(snapshot, "tasks", None) or ():
        for intr in getattr(task, "interrupts", None) or ():
            intr_dict = _as_dict(getattr(intr, "value", None))
            if intr_dict:
                interrupt_payload = intr_dict
                break
        if interrupt_payload:
            break

    review_dict: dict[str, Any] | None = None
    for key in ("review", "review_result", "reviewer_response", "review_response"):
        candidate = _as_dict(state.get(key))
        if candidate and "decision" in candidate:
            review_dict = candidate
            break
    if review_dict is None:
        for val in state.values():
            candidate = _as_dict(val)
            if candidate and "decision" in candidate and "findings" in candidate:
                review_dict = candidate
                break

    coder_dict: dict[str, Any] | None = None
    for key in ("code_changes", "coder_response", "code_response"):
        candidate = _as_dict(state.get(key))
        if candidate and "changes" in candidate:
            coder_dict = candidate
            break
    if coder_dict is None:
        for val in state.values():
            candidate = _as_dict(val)
            if candidate and "changes" in candidate and isinstance(candidate["changes"], list):
                coder_dict = candidate
                break

    findings: list[ReviewFindingRead] = []
    if review_dict and isinstance(review_dict.get("findings"), list):
        for item in review_dict["findings"]:
            item_dict = _as_dict(item)
            if item_dict:
                findings.append(
                    ReviewFindingRead(
                        severity=str(item_dict.get("severity", "medium")),
                        file_path=str(item_dict.get("file_path", "")),
                        description=str(item_dict.get("description", "")),
                        recommendation=str(item_dict.get("recommendation", "")),
                    )
                )

    changes: list[CodeChangeRead] = []
    if coder_dict and isinstance(coder_dict.get("changes"), list):
        for item in coder_dict["changes"]:
            item_dict = _as_dict(item)
            if item_dict:
                changes.append(
                    CodeChangeRead(
                        file_path=str(item_dict.get("file_path", "")),
                        change_type=str(item_dict.get("change_type", "modify")),
                        unified_diff=str(item_dict.get("unified_diff", "")),
                        explanation=str(item_dict.get("explanation", "")),
                    )
                )

    patch_text = ""
    for candidate_patch in (
        interrupt_payload.get("patch"),
        state.get("prepared_patch"),
        state.get("patch"),
    ):
        if isinstance(candidate_patch, str) and candidate_patch.strip():
            patch_text = candidate_patch
            break
        candidate_dict = _as_dict(candidate_patch)
        if candidate_dict and isinstance(candidate_dict.get("patch"), str):
            patch_text = candidate_dict["patch"]
            break

    if not patch_text and changes:
        patch_text = "\n".join(c.unified_diff for c in changes if c.unified_diff)

    tests_to_run = (
        state.get("tests_to_run")
        or (review_dict or {}).get("tests_to_run")
        or (coder_dict or {}).get("tests_to_run")
        or []
    )
    strengths = (review_dict or {}).get("strengths") or []

    return {
        "review_decision": (review_dict or {}).get("decision"),
        "review_summary": (review_dict or {}).get("summary")
        or (coder_dict or {}).get("summary")
        or interrupt_payload.get("summary"),
        "findings": findings,
        "strengths": [str(s) for s in strengths if isinstance(s, str)],
        "tests_to_run": [str(t) for t in tests_to_run if isinstance(t, str)],
        "changes": changes,
        "unified_diff": patch_text,
    }


@router.get(
    "",
    response_model=list[ApprovalQueueItemRead],
)
async def list_approvals(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    reviewer: Annotated[User, Depends(require_reviewer)],
) -> list[ApprovalQueueItemRead]:
    """List patch approvals enriched with task metadata, review artifacts, and execution results."""
    rows = db.execute(
        text(
            """
            SELECT
                pa.id AS approval_id,
                pa.task_id AS task_id,
                pa.agent_run_id AS agent_run_id,
                pa.patch_sha256 AS patch_sha256,
                pa.status AS status,
                pa.approved_by AS approved_by,
                pa.created_at AS created_at,
                pa.decided_at AS decided_at,
                pa.consumed_at AS consumed_at,
                t.title AS task_title,
                t.description AS task_description,
                t.repository_url AS repository_url,
                ar.thread_id AS thread_id,
                ar.status AS run_status,
                pe.id AS execution_id,
                pe.status AS execution_status,
                pe.error AS execution_error,
                pe.sandbox_id AS sandbox_id
            FROM patch_approvals pa
            JOIN tasks t ON t.id = pa.task_id
            LEFT JOIN agent_runs ar ON ar.id = pa.agent_run_id
            LEFT JOIN patch_executions pe ON pe.approval_id = pa.id
            ORDER BY pa.created_at DESC
            """
        )
    ).mappings().all()

    graph = getattr(request.app.state, "graph", None)
    items: list[ApprovalQueueItemRead] = []

    for row in rows:
        extracted: dict[str, Any] = {
            "review_decision": None,
            "review_summary": None,
            "findings": [],
            "strengths": [],
            "tests_to_run": [],
            "changes": [],
            "unified_diff": "",
        }

        thread_id = row.get("thread_id")
        if graph is not None and thread_id:
            try:
                snapshot = await graph.aget_state(
                    {"configurable": {"thread_id": str(thread_id)}}
                )
                extracted = _extract_checkpoint_review_data(snapshot)
            except Exception:
                pass

        test_results: list[TestEvidenceRead] = []
        execution_id = row.get("execution_id")
        if execution_id:
            try:
                ev_rows = db.execute(
                    text(
                        """
                        SELECT command, exit_code, stdout, stderr, timed_out
                        FROM patch_test_evidence
                        WHERE execution_id = :eid
                        ORDER BY sequence_number ASC
                        """
                    ),
                    {"eid": str(execution_id)},
                ).mappings().all()
                test_results = [
                    TestEvidenceRead(
                        command=str(ev["command"]),
                        exit_code=int(ev["exit_code"]),
                        stdout=str(ev["stdout"] or ""),
                        stderr=str(ev["stderr"] or ""),
                        timed_out=bool(ev["timed_out"]),
                    )
                    for ev in ev_rows
                ]
            except Exception:
                pass

        items.append(
            ApprovalQueueItemRead(
                approval_id=row["approval_id"],
                task_id=row["task_id"],
                agent_run_id=row["agent_run_id"],
                patch_sha256=row["patch_sha256"],
                status=row["status"],
                run_status=row["run_status"],
                execution_status=row.get("execution_status"),
                execution_error=row.get("execution_error"),
                sandbox_id=row.get("sandbox_id"),
                approved_by=row["approved_by"],
                created_at=row["created_at"],
                decided_at=row["decided_at"],
                consumed_at=row["consumed_at"],
                task_title=row["task_title"],
                task_description=row["task_description"],
                repository_url=row["repository_url"],
                test_results=test_results,
                **extracted,
            )
        )

    return items


@router.get(
    "/{approval_id}",
    response_model=ApprovalRead,
)
def get_approval(
    approval_id: UUID,
    service: Annotated[
        PatchApprovalService,
        Depends(get_patch_approval_service),
    ],
    reviewer: Annotated[User, Depends(require_reviewer)],
) -> ApprovalRead:
    try:
        approval = service.get_approval(str(approval_id))
    except PatchApprovalNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Approval not found.",
        ) from None

    return _approval_read(approval)


@router.post(
    "/{approval_id}/decision",
    response_model=ApprovalRead,
)
async def decide_approval(
    approval_id: UUID,
    payload: ApprovalDecisionRequest,
    request: Request,
    service: Annotated[
        PatchApprovalService,
        Depends(get_patch_approval_service),
    ],
    db: Annotated[Session, Depends(get_db)],
    reviewer: Annotated[User, Depends(require_reviewer)],
) -> ApprovalRead:
    """Persist a reviewer decision and resume its associated graph thread."""
    graph = getattr(request.app.state, "graph", None)
    if graph is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Agent graph is not available.",
        )

    approved = payload.decision == ApprovalDecision.APPROVE

    try:
        try:
            approval = service.decide_approval(
                approval_id=str(approval_id),
                approved=approved,
                actor_id=str(reviewer.id),
            )
        except ApprovalAlreadyDecidedError:
            approval = service.get_approval(str(approval_id))
            expected_status = "approved" if approved else "rejected"
            if approval.status.value != expected_status:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This approval has already been decided differently.",
                ) from None

        run_service = AgentRunService(db)
        run = run_service.get_run(approval.agent_run_id)

        if run.task_id != approval.task_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Approval and agent run do not belong to the same task.",
            )

        config = {"configurable": {"thread_id": run.thread_id}}

        if run.status == AgentRunStatus.AWAITING_APPROVAL:
            if await _is_graph_interrupted(graph, config):
                resumed_state = await graph.ainvoke(
                    Command(resume=True),
                    config=config,
                )

                current_run = run_service.get_run(run.id)
                if not approved and current_run.status == AgentRunStatus.AWAITING_APPROVAL:
                    run_service.update_status(
                        run.id,
                        AgentRunStatus.REJECTED,
                    )
                elif (
                    approved
                    and isinstance(resumed_state, dict)
                    and resumed_state.get("status") == "failed"
                    and current_run.status == AgentRunStatus.AWAITING_APPROVAL
                ):
                    run_service.update_status(
                        run.id,
                        AgentRunStatus.FAILED,
                    )
        elif run.status in {
            AgentRunStatus.EXECUTING,
            AgentRunStatus.SUCCEEDED,
            AgentRunStatus.REJECTED,
            AgentRunStatus.FAILED,
        }:
            if run.status == AgentRunStatus.REJECTED and approved:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="The agent run has already been rejected.",
                )
        else:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "The agent run is not waiting for a human approval "
                    f"(current status: {run.status.value})."
                ),
            )

        final_run = run_service.get_run(run.id)
        if final_run.status == AgentRunStatus.SUCCEEDED:
            db.execute(
                text("UPDATE tasks SET status = 'completed', updated_at = NOW() WHERE id = :tid"),
                {"tid": str(run.task_id)},
            )
            db.commit()
        elif final_run.status in {AgentRunStatus.FAILED, AgentRunStatus.REJECTED}:
            db.execute(
                text("UPDATE tasks SET status = :st, updated_at = NOW() WHERE id = :tid"),
                {"st": final_run.status.value, "tid": str(run.task_id)},
            )
            db.commit()

    except PatchApprovalNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Approval not found.",
        ) from None
    except (PatchApprovalStateError, AgentRunNotFoundError):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Approval or associated agent run is in an invalid state.",
        ) from None
    except InvalidAgentRunTransitionError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Agent run cannot transition to the requested state.",
        ) from None
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "The decision was saved, but the agent workflow could not "
                "be resumed. Retry the same decision."
            ),
        ) from exc

    approval = service.get_approval(str(approval_id))
    return _approval_read(approval)