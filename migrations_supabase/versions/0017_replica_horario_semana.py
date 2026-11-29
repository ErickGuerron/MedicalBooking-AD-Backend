"""Replica: a doctor's confirmed week and its free slots, read-only for the reader role.

Revision ID: s0017_replica_horario_semana
Revises: s0016_replica_cita_place

The SQL file is the single source of the change.
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "s0017_replica_horario_semana"
down_revision = "s0016_replica_cita_place"
branch_labels = None
depends_on = None

_SQL_FILE = Path(__file__).resolve().parents[1] / "sql" / "0017_replica_horario_semana.sql"


def upgrade() -> None:
    op.get_bind().exec_driver_sql(_SQL_FILE.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.get_bind().exec_driver_sql("DROP TABLE IF EXISTS replica.horarios_semana;")
