"""Replica: the declared weekly work hours (scheduling), read-only for the reader role.

Revision ID: s0015_replica_work_hours
Revises: s0014_replica_service_dependency

The SQL file is the single source of the change.
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "s0015_replica_work_hours"
down_revision = "s0014_replica_service_dependency"
branch_labels = None
depends_on = None

_SQL_FILE = Path(__file__).resolve().parents[1] / "sql" / "0015_replica_work_hours.sql"


def upgrade() -> None:
    op.get_bind().exec_driver_sql(_SQL_FILE.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.get_bind().exec_driver_sql("DROP TABLE IF EXISTS replica.horarios_trabajo_version;")
