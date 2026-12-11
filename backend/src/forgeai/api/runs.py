import asyncio
import logging
from typing import Annotated
from uuid import UUID
from sqlalchemy import text

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from forgeai.api.dependencies.auth import get_current_user
from forgeai.api.schemas.agent_run import AgentRunRead
from forgeai.application.agent_run_service import (
    AgentRunNotFoundError,
    AgentRunService,
    AgentRunStatus,
)
from forgeai.application.task_service import TaskNotFoundError, TaskService
from forgeai.infrastructure.models.user import User
from forgeai.infrastructure.session import SessionLocal, get_db

logger = logging.getLogger(__name__)


router = APIRouter(
    prefix="/api/v1/tasks",
    tags=["agent-runs"],
)

runs_collection_router = APIRouter(
    prefix="/api/v1/runs",
    tags=["agent-runs"],
)


@runs_collection_router.get("", response_model=list[AgentRunRead])
def list_agent_runs(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    task_id: UUID | None = None,
) -> list[AgentRunRead]:
    runs = AgentRunService(db).list_runs(
        offset=offset,
        limit=limit,
        task_id=task_id,
    )
    return [AgentRunRead.model_validate(run) for run in runs]


@runs_collection_router.get("/{run_id}", response_model=AgentRunRead)
def get_agent_run(
    run_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> AgentRunRead:
    try:
        run = AgentRunService(db).get_run(str(run_id))
    except AgentRunNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail=str(exc),
        ) from exc

    return AgentRunRead.model_validate(run)


def determine_run_status(result: dict) -> AgentRunStatus:
    """Determine the AgentRun status from the graph's final state."""

    result_status = result.get("status")
    review = result.get("review") or {}
    review_decision = review.get("decision")

    if result_status in {"failed", "review_attempts_exhausted"}:
        return AgentRunStatus.FAILED

    if result_status == "rejected" or review_decision == "rejected":
        return AgentRunStatus.REJECTED

    if review_decision == "approved":
        return AgentRunStatus.AWAITING_APPROVAL

    if result_status == "succeeded":
        return AgentRunStatus.SUCCEEDED

    return AgentRunStatus.FAILED


async def is_graph_interrupted(graph, config: dict) -> bool:
    """Check whether LangGraph is currently paused by an interrupt."""

    snapshot = await graph.aget_state(config)

    return any(
        task.interrupts
        for task in snapshot.tasks
    )


class ExecutionLeaseLostError(RuntimeError):
    """Raised when an agent run can no longer renew its execution lease."""


async def execute_agent_run(
    graph,
    telemetry,
    lease_owner: str,
    task_id: str,
    run_id: str,
    thread_id: str,
    task_description: str,
    repository_url: str,
) -> None:
    """Execute an agent run while periodically renewing its lease."""

    # 1. Acquire the execution lease using a short-lived DB session.
    try:
        with SessionLocal() as session:
            AgentRunService(session).acquire_execution_lease(
                run_id,
                lease_owner,
            )
    except Exception:
        logger.exception(
            "Could not acquire execution lease. run_id=%s",
            run_id,
        )
        try:
            with SessionLocal() as session:
                AgentRunService(session).update_status(
                    run_id,
                    AgentRunStatus.FAILED,
                )
        except Exception:
            logger.exception(
                "Failed to persist failed run status after lease acquisition failure. run_id=%s",
                run_id,
            )
        return

    initial_state = {
        "task_id": task_id,
        "agent_run_id": run_id,
        "task_description": task_description,
        "repository_url": repository_url,
    }

    config = {"configurable": {"thread_id": thread_id}}

    print(
        f"[RUN DEBUG] Background execution started: run_id={run_id}",
        flush=True,
    )

    # 2. Define the graph execution separately.
    async def invoke_graph() -> AgentRunStatus:
        print(
            f"[RUN DEBUG] About to invoke graph: run_id={run_id}",
            flush=True,
        )

        if telemetry is not None:
            with telemetry.span(
                name="forgeai.agent_run",
                input_data={"operation": "graph.ainvoke"},
                metadata={
                    "task_id": task_id,
                    "agent_run_id": run_id,
                    "thread_id": thread_id,
                },
            ) as observation:
                result = await graph.ainvoke(
                    initial_state,
                    config=config,
                )

                final_status = (
                    AgentRunStatus.AWAITING_APPROVAL
                    if await is_graph_interrupted(graph, config)
                    else determine_run_status(result)
                )

                observation.update(
                    output={"status": final_status.value}
                )
        else:
            result = await graph.ainvoke(
                initial_state,
                config=config,
            )

            final_status = (
                AgentRunStatus.AWAITING_APPROVAL
                if await is_graph_interrupted(graph, config)
                else determine_run_status(result)
            )

        return final_status

    # 3. Renew the lease every 20 seconds.
    async def maintain_execution_lease() -> None:
        while True:
            await asyncio.sleep(20)

            with SessionLocal() as session:
                renewed = AgentRunService(session).renew_execution_lease(
                    run_id,
                    lease_owner,
                )

            if not renewed:
                raise ExecutionLeaseLostError(
                    f"Execution lease renewal failed for run {run_id}."
                )

            logger.debug(
                "Execution lease renewed. run_id=%s",
                run_id,
            )

    graph_task = None
    heartbeat_task = None

    try:
        # 4. Run the graph and heartbeat concurrently.
        graph_task = asyncio.create_task(invoke_graph())
        heartbeat_task = asyncio.create_task(
            maintain_execution_lease()
        )

        done, _ = await asyncio.wait(
            {graph_task, heartbeat_task},
            return_when=asyncio.FIRST_COMPLETED,
        )

        # If the heartbeat finishes first, lease renewal has failed
        # or the heartbeat stopped unexpectedly.
        if heartbeat_task in done:
            try:
                await heartbeat_task
            except Exception as exc:
                graph_task.cancel()
                await asyncio.gather(
                    graph_task,
                    return_exceptions=True,
                )

                raise ExecutionLeaseLostError(
                    f"Heartbeat failed for run {run_id}."
                ) from exc

            graph_task.cancel()
            await asyncio.gather(
                graph_task,
                return_exceptions=True,
            )

            raise ExecutionLeaseLostError(
                f"Heartbeat stopped unexpectedly for run {run_id}."
            )

        # 5. The graph completed before the next heartbeat.
        final_status = await graph_task

        print(
            f"[RUN DEBUG] Graph execution completed: "
            f"run_id={run_id}, status={final_status.value}",
            flush=True,
        )

        # 6. Persist the final status using a fresh DB session.
        with SessionLocal() as session:
            AgentRunService(session).update_status(
                run_id,
                final_status,
            )
            task_status = (
                "completed"
                if final_status == AgentRunStatus.SUCCEEDED
                else final_status.value
            )
            session.execute(
                text("UPDATE tasks SET status = :st, updated_at = NOW() WHERE id = :tid"),
                {"st": task_status, "tid": task_id},
            )
            session.commit()

    except ExecutionLeaseLostError:
        logger.exception(
            "Execution lease lost. Run will not be updated by this worker. "
            "run_id=%s",
            run_id,
        )
        

    except Exception:
        logger.exception(
            "Agent execution failed. run_id=%s task_id=%s",
            run_id,
            task_id,
        )

        try:
            with SessionLocal() as session:
                AgentRunService(session).update_status(
                    run_id,
                    AgentRunStatus.FAILED,
                )
                session.execute(
                    text("UPDATE tasks SET status = 'failed', updated_at = NOW() WHERE id = :tid"),
                    {"tid": task_id},
                )
                session.commit()
        except Exception:
            logger.exception(
                "Failed to persist failed run status. run_id=%s",
                run_id,
            )

    finally:
        # 7. Stop the heartbeat when graph execution ends.
        if heartbeat_task is not None:
            heartbeat_task.cancel()

            await asyncio.gather(
                heartbeat_task,
                return_exceptions=True,
            )


@router.post(
    "/{task_id}/runs",
    response_model=AgentRunRead,
    status_code=status.HTTP_201_CREATED,
)
def start_agent_run(
    task_id: UUID,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> AgentRunRead:
    """Create an AgentRun and execute the LangGraph workflow."""

    # 1. Retrieve the requested task.
    task_service = TaskService(db)

    try:
        task = task_service.get_task(task_id)
    except TaskNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    # 2. Verify that the graph is available.
    graph = getattr(request.app.state, "graph", None)

    if graph is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Agent graph is not available.",
        )

    telemetry = getattr(request.app.state, "telemetry", None)

    lease_owner = getattr(
        request.app.state,
        "agent_run_lease_owner",
        None,
    )

    if not lease_owner:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Agent run execution owner is not configured.",
        )

    with SessionLocal() as session:
        run_service = AgentRunService(session)
        run = run_service.create_run(
            str(task.id),
            lease_owner=lease_owner,
        )
        db.execute(
            text("UPDATE tasks SET status = 'in_progress', updated_at = NOW() WHERE id = :tid"),
            {"tid": str(task.id)},
        )
        db.commit()
        background_tasks.add_task(
            execute_agent_run,
            graph,
            telemetry,
            lease_owner,
            str(task.id),
            str(run.id),
            run.thread_id,
            task.description,
            str(task.repository_url),
        )
        return AgentRunRead.model_validate(run)