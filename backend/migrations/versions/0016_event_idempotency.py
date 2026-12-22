"""Ключ идемпотентности события и запись решения

Revision ID: 0016_event_idempotency
Revises: 0015_tariff_single_active
Create Date: 2026-12-23

Источник повторяет отправку, если не получил ответа. Уникальный event_id не даёт
повтору стать вторым событием. session_action/barrier — причина решения для разбора.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016_event_idempotency"
down_revision: str | None = "0015_tariff_single_active"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "recognition_event"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("event_id", sa.String(64), nullable=True))
    op.add_column(_TABLE, sa.Column("session_action", sa.String(32), nullable=True))
    op.add_column(_TABLE, sa.Column("session_id", sa.Integer(), nullable=True))
    op.add_column(_TABLE, sa.Column("barrier", sa.String(8), nullable=True))
    op.create_unique_constraint("uq_recognition_event_event_id", _TABLE, ["event_id"])


def downgrade() -> None:
    op.drop_constraint("uq_recognition_event_event_id", _TABLE, type_="unique")
    for name in ("barrier", "session_id", "session_action", "event_id"):
        op.drop_column(_TABLE, name)
