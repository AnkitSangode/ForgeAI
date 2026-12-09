
"""add agent run execution leases

Revision ID: 3538d39c8f8f
Revises: 7d2a6c9e4f10
Create Date: 2026-12-09 13:47:29.857796
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3538d39c8f8f"
down_revision: str | Sequence[str] | None = "7d2a6c9e4f10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add execution lease columns to agent_runs."""
    op.add_column(
        "agent_runs",
        sa.Column("lease_owner", sa.String(length=100), nullable=True),
    )
    op.add_column(
        "agent_runs",
        sa.Column(
            "lease_expires_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )


def downgrade() -> None:
    """Remove execution lease columns from agent_runs."""
    op.drop_column("agent_runs", "lease_expires_at")
    op.drop_column("agent_runs", "lease_owner")
