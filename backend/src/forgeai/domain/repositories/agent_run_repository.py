from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from uuid import UUID

from forgeai.domain.agent_run import AgentRun


class AgentRunRepository(ABC):
    @abstractmethod
    def create(self, run: AgentRun) -> AgentRun:
        raise NotImplementedError

    @abstractmethod
    def get_by_id(self, run_id: UUID) -> AgentRun | None:
        raise NotImplementedError

    @abstractmethod
    def list(
        self,
        *,
        offset: int = 0,
        limit: int = 50,
        task_id: UUID | None = None,
    ) -> list[AgentRun]:
        raise NotImplementedError

    @abstractmethod
    def get_by_thread_id(self, thread_id: str) -> AgentRun | None:
        raise NotImplementedError

    @abstractmethod
    def update(self, run: AgentRun) -> AgentRun:
        raise NotImplementedError

    @abstractmethod
    def get_by_id_for_update(self, run_id: UUID) -> AgentRun | None:
        """Retrieve and lock an agent run for a transactional update."""
        raise NotImplementedError

    @abstractmethod
    def list_expired_leases(self, now: datetime) -> list[AgentRun]:
        """Return pending or running agent runs with expired leases."""
        raise NotImplementedError