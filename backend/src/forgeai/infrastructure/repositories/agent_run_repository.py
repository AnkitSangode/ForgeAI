from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from forgeai.domain.agent_run import AgentRun, AgentRunStatus
from forgeai.domain.repositories.agent_run_repository import (
    AgentRunRepository,
)
from forgeai.infrastructure.models.agent_run import AgentRun as AgentRunModel


class SQLAlchemyAgentRunRepository(AgentRunRepository):
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, run: AgentRun) -> AgentRun:
        model = AgentRunModel(
            id=UUID(run.id),
            task_id=UUID(run.task_id),
            thread_id=run.thread_id,
            status=run.status.value,
            created_at=run.created_at,
            updated_at=run.updated_at,
            lease_owner=run.lease_owner,
            lease_expires_at=run.lease_expires_at,
        )

        self.session.add(model)
        self.session.flush()

        return run

    def get_by_id(self, run_id: UUID) -> AgentRun | None:
        statement = select(AgentRunModel).where(AgentRunModel.id == run_id)
        model = self.session.scalar(statement)

        return self._to_domain(model) if model else None

    def list(
        self,
        *,
        offset: int = 0,
        limit: int = 50,
        task_id: UUID | None = None,
    ) -> list[AgentRun]:
        statement = select(AgentRunModel)
        if task_id is not None:
            statement = statement.where(AgentRunModel.task_id == task_id)
        statement = (
            statement.order_by(AgentRunModel.created_at.desc(), AgentRunModel.id.desc())
            .offset(offset)
            .limit(limit)
        )
        models = self.session.scalars(statement).all()
        return [self._to_domain(model) for model in models]

    def get_by_thread_id(self, thread_id: str) -> AgentRun | None:
        statement = select(AgentRunModel).where(AgentRunModel.thread_id == thread_id)
        model = self.session.scalar(statement)

        return self._to_domain(model) if model else None

    def update(self, run: AgentRun) -> AgentRun:
        model = self.session.get(AgentRunModel, UUID(run.id))

        if model is None:
            raise ValueError("Agent run does not exist.")

        model.status = run.status.value
        model.thread_id = run.thread_id
        model.updated_at = run.updated_at
        model.lease_owner = run.lease_owner
        model.lease_expires_at = run.lease_expires_at

        self.session.flush()

        return run

    @staticmethod
    def _to_domain(model: AgentRunModel) -> AgentRun:
        return AgentRun(
            id=str(model.id),
            task_id=str(model.task_id),
            thread_id=model.thread_id,
            status=AgentRunStatus(model.status),
            created_at=model.created_at,
            updated_at=model.updated_at,
            lease_owner=model.lease_owner,
            lease_expires_at=model.lease_expires_at,
        )

    def get_by_id_for_update(self, run_id: UUID) -> AgentRun | None:
        statement = (
            select(AgentRunModel)
            .where(AgentRunModel.id == run_id)
            .with_for_update()
        )

        model = self.session.scalar(statement)

        return self._to_domain(model) if model else None

    def list_expired_leases(self, now: datetime) -> list[AgentRun]:
        statement = (
            select(AgentRunModel)
            .where(
                AgentRunModel.status.in_(["pending", "running"]),
                or_(
                    AgentRunModel.lease_expires_at.is_(None),
                    AgentRunModel.lease_expires_at <= now,
                ),
            )
            .order_by(
                AgentRunModel.lease_expires_at.asc().nulls_first(),
                AgentRunModel.updated_at.asc(),
            )
        )

        models = self.session.scalars(statement).all()

        return [self._to_domain(model) for model in models]