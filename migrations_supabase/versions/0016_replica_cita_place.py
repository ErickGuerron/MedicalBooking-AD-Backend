"""Replica: the consultorio and sede of each appointment, set by the directory sync.

Revision ID: s0016_replica_cita_place
Revises: s0015_replica_work_hours

The SQL file is the single source of the change.
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "s0016_replica_cita_place"
down_revision = "s0015_replica_work_hours"
branch_labels = None
depends_on = None

_SQL_FILE = Path(__file__).resolve().parents[1] / "sql" / "0016_replica_cita_place.sql"


def upgrade() -> None:
    op.get_bind().exec_driver_sql(_SQL_FILE.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        "ALTER TABLE replica.citas DROP COLUMN IF EXISTS consultorio_id, "
        "DROP COLUMN IF EXISTS consultorio_nombre, DROP COLUMN IF EXISTS sede_id, "
        "DROP COLUMN IF EXISTS sede_nombre;"
    )
