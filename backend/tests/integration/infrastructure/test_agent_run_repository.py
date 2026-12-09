from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from forgeai.domain.agent_run import AgentRun, AgentRunStatus
from forgeai.infrastructure.models import Task
from forgeai.infrastructure.models.agent_run import AgentRun as AgentRunModel
from forgeai.infrastructure.repositories.agent_run_repository import (
    SQLAlchemyAgentRunRepository,
)


@pytest.fixture
def task(db_session: Session) -> Task:
    task = Task(
        title="Fix authentication bug",
        description="Fix token validation in the authentication module.",
        repository_url="https://github.com/example/repository",
    )
    db_session.add(task)
    db_session.flush()
    return task


@pytest.fixture
def repository(db_session: Session) -> SQLAlchemyAgentRunRepository:
    return SQLAlchemyAgentRunRepository(db_session)


@pytest.fixture
def sample_run(task: Task) -> AgentRun:
    now = datetime.now(UTC)

    return AgentRun(
        id=str(uuid4()),
        task_id=str(task.id),
        thread_id=str(uuid4()),
        status=AgentRunStatus.PENDING,
        created_at=now,
        updated_at=now,
    )


def test_create_agent_run_persists_record(
    db_session: Session,
    repository: SQLAlchemyAgentRunRepository,
    sample_run: AgentRun,
) -> None:
    created_run = repository.create(sample_run)
    db_session.commit()

    persisted = db_session.get(AgentRunModel, UUID(sample_run.id))

    assert created_run == sample_run
    assert persisted is not None
    assert persisted.task_id == UUID(sample_run.task_id)
    assert persisted.thread_id == sample_run.thread_id
    assert persisted.status == AgentRunStatus.PENDING.value


def test_get_by_id_returns_agent_run(
    db_session: Session,
    repository: SQLAlchemyAgentRunRepository,
    sample_run: AgentRun,
) -> None:
    repository.create(sample_run)
    db_session.commit()

    result = repository.get_by_id(UUID(sample_run.id))

    assert result is not None
    assert result.id == sample_run.id
    assert result.task_id == sample_run.task_id
    assert result.thread_id == sample_run.thread_id
    assert result.status == AgentRunStatus.PENDING


def test_get_by_id_returns_none_for_missing_run(
    repository: SQLAlchemyAgentRunRepository,
) -> None:
    result = repository.get_by_id(uuid4())

    assert result is None


def test_get_by_thread_id_returns_agent_run(
    db_session: Session,
    repository: SQLAlchemyAgentRunRepository,
    sample_run: AgentRun,
) -> None:
    repository.create(sample_run)
    db_session.commit()

    result = repository.get_by_thread_id(sample_run.thread_id)

    assert result is not None
    assert result.id == sample_run.id
    assert result.thread_id == sample_run.thread_id


def test_get_by_thread_id_returns_none_for_missing_thread(
    repository: SQLAlchemyAgentRunRepository,
) -> None:
    result = repository.get_by_thread_id(str(uuid4()))

    assert result is None


def test_update_agent_run_persists_status(
    db_session: Session,
    repository: SQLAlchemyAgentRunRepository,
    sample_run: AgentRun,
) -> None:
    repository.create(sample_run)
    db_session.commit()

    updated_run = AgentRun(
        id=sample_run.id,
        task_id=sample_run.task_id,
        thread_id=sample_run.thread_id,
        status=AgentRunStatus.RUNNING,
        created_at=sample_run.created_at,
        updated_at=sample_run.updated_at + timedelta(seconds=1),
    )

    repository.update(updated_run)
    db_session.commit()

    result = repository.get_by_id(UUID(sample_run.id))

    assert result is not None
    assert result.status == AgentRunStatus.RUNNING
    assert result.updated_at == updated_run.updated_at


def test_update_missing_agent_run_raises_error(
    repository: SQLAlchemyAgentRunRepository,
    sample_run: AgentRun,
) -> None:
    with pytest.raises(ValueError, match="Agent run does not exist"):
        repository.update(sample_run)

def test_list_expired_leases_returns_only_expired_pending_and_running_runs(
    db_session: Session,
    repository: SQLAlchemyAgentRunRepository,
    sample_run: AgentRun,
) -> None:
    now = datetime.now(UTC)

    test_runs = [
        # Expired PENDING run: should be returned.
        (
            AgentRunStatus.PENDING,
            now - timedelta(minutes=2),
            "expired-pending",
        ),
        # Expired RUNNING run: should be returned.
        (
            AgentRunStatus.RUNNING,
            now - timedelta(minutes=1),
            "expired-running",
        ),
        # Future PENDING lease: should not be returned.
        (
            AgentRunStatus.PENDING,
            now + timedelta(minutes=5),
            "future-pending",
        ),
        # AWAITING_APPROVAL: should not be returned.
        (
            AgentRunStatus.AWAITING_APPROVAL,
            now - timedelta(minutes=3),
            "approval",
        ),
        # EXECUTING: should not be returned.
        (
            AgentRunStatus.EXECUTING,
            now - timedelta(minutes=4),
            "executing",
        ),
    ]

    expected_ids = []

    for run_status, lease_expiry, _ in test_runs:
        run = AgentRun(
            id=str(uuid4()),
            task_id=sample_run.task_id,
            thread_id=str(uuid4()),
            status=run_status,
            created_at=now,
            updated_at=now,
            lease_owner="test-worker",
            lease_expires_at=lease_expiry,
        )

        repository.create(run)

        if run_status in {
            AgentRunStatus.PENDING,
            AgentRunStatus.RUNNING,
        } and lease_expiry <= now:
            expected_ids.append(run.id)

    # Also create a PENDING run without a lease expiration.
    run_without_lease = AgentRun(
        id=str(uuid4()),
        task_id=sample_run.task_id,
        thread_id=str(uuid4()),
        status=AgentRunStatus.PENDING,
        created_at=now,
        updated_at=now,
        lease_owner=None,
        lease_expires_at=None,
    )

    repository.create(run_without_lease)

    db_session.commit()

    expired_runs = repository.list_expired_leases(now)

    actual_ids = [run.id for run in expired_runs]

    assert set(actual_ids) == set(expected_ids)
    assert len(actual_ids) == 2

    assert all(
        run.status in {
            AgentRunStatus.PENDING,
            AgentRunStatus.RUNNING,
        }
        for run in expired_runs
    )


def test_list_expired_leases_returns_empty_when_no_expired_leases(
    db_session: Session,
    repository: SQLAlchemyAgentRunRepository,
    sample_run: AgentRun,
) -> None:
    now = datetime.now(UTC)

    run = AgentRun(
        id=sample_run.id,
        task_id=sample_run.task_id,
        thread_id=sample_run.thread_id,
        status=AgentRunStatus.PENDING,
        created_at=now,
        updated_at=now,
        lease_owner="test-worker",
        lease_expires_at=now + timedelta(minutes=5),
    )

    repository.create(run)
    db_session.commit()

    result = repository.list_expired_leases(now)

    assert result == []