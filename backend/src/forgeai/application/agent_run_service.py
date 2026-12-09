from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from forgeai.domain.agent_run import AgentRun, AgentRunStatus
from forgeai.domain.repositories.agent_run_repository import (
    AgentRunRepository,
)
from forgeai.infrastructure.repositories.agent_run_repository import (
    SQLAlchemyAgentRunRepository,
)


class AgentRunNotFoundError(Exception):
    pass


class InvalidAgentRunTransitionError(ValueError):
    """Raised when an agent run attempts an invalid status transition."""


class AgentRunLeaseError(Exception):
    """Raised when an agent run cannot acquire or renew its execution lease."""


class AgentRunService:

    DEFAULT_LEASE_TTL_SECONDS = 60

    ALLOWED_TRANSITIONS = {
        AgentRunStatus.PENDING: {
            AgentRunStatus.RUNNING,
            AgentRunStatus.FAILED,
        },
        AgentRunStatus.RUNNING: {
            AgentRunStatus.AWAITING_APPROVAL,
            AgentRunStatus.REJECTED,
            AgentRunStatus.FAILED,
            AgentRunStatus.SUCCEEDED,
        },
        AgentRunStatus.AWAITING_APPROVAL: {
            AgentRunStatus.EXECUTING,
            AgentRunStatus.REJECTED,
            AgentRunStatus.FAILED,
        },
        AgentRunStatus.EXECUTING: {
            AgentRunStatus.SUCCEEDED,
            AgentRunStatus.FAILED,
        },
        AgentRunStatus.SUCCEEDED: set(),
        AgentRunStatus.REJECTED: set(),
        AgentRunStatus.FAILED: set(),
    }

    def __init__(
        self,
        session: Session,
        repository: AgentRunRepository | None = None,
    ) -> None:
        self.session = session
        self.repository = repository or SQLAlchemyAgentRunRepository(session)

    def create_run(
        self,
        task_id: str,
        *,
        lease_owner: str | None = None,
        lease_ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
    ) -> AgentRun:
        if lease_ttl_seconds <= 0:
            raise ValueError("lease_ttl_seconds must be positive")

        run_id = uuid4()
        now = datetime.now(UTC)

        run = AgentRun(
            id=str(run_id),
            task_id=task_id,
            thread_id=str(run_id),
            status=AgentRunStatus.PENDING,
            created_at=now,
            updated_at=now,
            lease_owner=lease_owner,
            lease_expires_at=(
                now + timedelta(seconds=lease_ttl_seconds)
                if lease_owner is not None
                else None
            ),
        )

        try:
            self.repository.create(run)
            self.session.commit()
            return run
        except Exception:
            self.session.rollback()
            raise

    def acquire_execution_lease(
        self,
        run_id: str,
        lease_owner: str,
        lease_ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
    ) -> AgentRun:
        if not lease_owner:
            raise ValueError("lease_owner must not be empty")
        if lease_ttl_seconds <= 0:
            raise ValueError("lease_ttl_seconds must be positive")

        try:
            run = self.repository.get_by_id_for_update(UUID(run_id))

            if run is None:
                raise AgentRunNotFoundError(
                    f"Agent run '{run_id}' was not found."
                )

            now = datetime.now(UTC)

            if run.status != AgentRunStatus.PENDING:
                raise AgentRunLeaseError(
                    f"Cannot acquire lease for run in "
                    f"'{run.status.value}' status."
                )

            if run.lease_owner != lease_owner:
                raise AgentRunLeaseError(
                    "Agent run lease belongs to another process."
                )

            if run.lease_expires_at is None or run.lease_expires_at <= now:
                raise AgentRunLeaseError(
                    "Agent run execution lease has expired."
                )

            updated_run = replace(
                run,
                status=AgentRunStatus.RUNNING,
                updated_at=now,
                lease_expires_at=now + timedelta(
                    seconds=lease_ttl_seconds
                ),
            )

            self.repository.update(updated_run)
            self.session.commit()

            return updated_run

        except Exception:
            self.session.rollback()
            raise

    def renew_execution_lease(
        self,
        run_id: str,
        lease_owner: str,
        lease_ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
    ) -> bool:
        if lease_ttl_seconds <= 0:
            raise ValueError("lease_ttl_seconds must be positive")

        try:
            run = self.repository.get_by_id_for_update(UUID(run_id))

            if run is None:
                raise AgentRunNotFoundError(
                    f"Agent run '{run_id}' was not found."
                )

            now = datetime.now(UTC)

            if (
                run.status != AgentRunStatus.RUNNING
                or run.lease_owner != lease_owner
                or run.lease_expires_at is None
                or run.lease_expires_at <= now
            ):
                self.session.rollback()
                return False

            renewed_run = replace(
                run,
                lease_expires_at=now + timedelta(
                    seconds=lease_ttl_seconds
                ),
            )

            self.repository.update(renewed_run)
            self.session.commit()

            return True

        except Exception:
            self.session.rollback()
            raise

    def recover_expired_leases(
        self,
        now: datetime | None = None,
    ) -> int:
        recovery_time = now or datetime.now(UTC)
        recovered_count = 0

        try:
            expired_runs = self.repository.list_expired_leases(
                recovery_time
            )

            for candidate in expired_runs:
                run = self.repository.get_by_id_for_update(
                    UUID(candidate.id)
                )

                if run is None:
                    continue

                if run.status not in {
                    AgentRunStatus.PENDING,
                    AgentRunStatus.RUNNING,
                }:
                    continue

                if (
                    run.lease_expires_at is not None
                    and run.lease_expires_at > recovery_time
                ):
                    continue

                failed_run = replace(
                    run,
                    status=AgentRunStatus.FAILED,
                    updated_at=recovery_time,
                    lease_owner=None,
                    lease_expires_at=None,
                )

                self.repository.update(failed_run)
                self.session.commit()
                recovered_count += 1

            return recovered_count

        except Exception:
            self.session.rollback()
            raise

    def fail_runs_for_owner(
        self,
        lease_owner: str,
        now: datetime | None = None,
    ) -> int:
        """Mark active runs owned by a shutting-down process as failed."""
        if not lease_owner:
            return 0

        failure_time = now or datetime.now(UTC)
        failed_count = 0
        offset = 0
        batch_size = 100

        try:
            while True:
                batch = self.repository.list(
                    offset=offset,
                    limit=batch_size,
                )
                if not batch:
                    break

                for candidate in batch:
                    if candidate.lease_owner != lease_owner:
                        continue
                    if candidate.status not in {
                        AgentRunStatus.PENDING,
                        AgentRunStatus.RUNNING,
                        AgentRunStatus.EXECUTING,
                    }:
                        continue

                    run = self.repository.get_by_id_for_update(
                        UUID(candidate.id)
                    )
                    if run is None or run.lease_owner != lease_owner:
                        continue
                    if run.status not in {
                        AgentRunStatus.PENDING,
                        AgentRunStatus.RUNNING,
                        AgentRunStatus.EXECUTING,
                    }:
                        continue

                    failed_run = replace(
                        run,
                        status=AgentRunStatus.FAILED,
                        updated_at=failure_time,
                        lease_owner=None,
                        lease_expires_at=None,
                    )

                    self.repository.update(failed_run)
                    self.session.commit()
                    failed_count += 1

                if len(batch) < batch_size:
                    break
                offset += batch_size

            return failed_count

        except Exception:
            self.session.rollback()
            raise

    def list_runs(
        self,
        *,
        offset: int = 0,
        limit: int = 50,
        task_id: UUID | None = None,
    ) -> list[AgentRun]:
        if offset < 0:
            raise ValueError("offset must be non-negative")
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        return self.repository.list(
            offset=offset,
            limit=limit,
            task_id=task_id,
        )

    def get_run(self, run_id: str) -> AgentRun:
        run = self.repository.get_by_id(UUID(run_id))

        if run is None:
            raise AgentRunNotFoundError(
                f"Agent run '{run_id}' was not found."
            )

        return run

    def get_run_by_thread_id(self, thread_id: str) -> AgentRun | None:
        return self.repository.get_by_thread_id(thread_id)

    def update_status(
        self,
        run_id: str,
        status: AgentRunStatus,
    ) -> AgentRun:
        try:
            run = self.repository.get_by_id(UUID(run_id))

            if run is None:
                raise AgentRunNotFoundError(
                    f"Agent run '{run_id}' was not found."
                )

            if run.status == status:
                return run

            allowed_statuses = self.ALLOWED_TRANSITIONS[run.status]

            if status not in allowed_statuses:
                raise InvalidAgentRunTransitionError(
                    f"Cannot transition agent run from "
                    f"'{run.status.value}' to '{status.value}'."
                )

            updated_run = replace(
                run,
                status=status,
                updated_at=datetime.now(UTC),
                lease_owner=(
                    run.lease_owner
                    if status == AgentRunStatus.RUNNING
                    else None
                ),
                lease_expires_at=(
                    run.lease_expires_at
                    if status == AgentRunStatus.RUNNING
                    else None
                ),
            )

            self.repository.update(updated_run)
            self.session.commit()

            return updated_run

        except Exception:
            self.session.rollback()
            raise