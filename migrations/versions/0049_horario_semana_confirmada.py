"""Confirmation of a doctor's week of hours, once the administrator generates its slots.

Revision ID: 0049_horario_semana_confirmada
Revises: 0048_cita_reembolso_automatico
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

from medicalbooking.shared.infrastructure.tsql import split_batches

revision = "0049_horario_semana_confirmada"
down_revision = "0048_cita_reembolso_automatico"
branch_labels = None
depends_on = None

_SQL_FILE = Path(__file__).resolve().parents[1] / "sql" / "0049_horario_semana_confirmada.sql"


def upgrade() -> None:
    connection = op.get_bind()
    for batch in split_batches(_SQL_FILE.read_text(encoding="utf-8")):
        connection.exec_driver_sql(batch)


def downgrade() -> None:
    connection = op.get_bind()
    connection.exec_driver_sql(
        "IF OBJECT_ID(N'[horarios_semana_confirmada]', N'U') IS NOT NULL "
        "DROP TABLE [horarios_semana_confirmada]"
    )
