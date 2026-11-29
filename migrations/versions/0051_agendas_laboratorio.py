"""Agendas can belong to the laboratory staff member in charge of a week.

Revision ID: 0051_agendas_laboratorio
Revises: 0050_sedes_coordenadas
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

from medicalbooking.shared.infrastructure.tsql import split_batches

revision = "0051_agendas_laboratorio"
down_revision = "0050_sedes_coordenadas"
branch_labels = None
depends_on = None

_SQL_FILE = Path(__file__).resolve().parents[1] / "sql" / "0051_agendas_laboratorio.sql"


def upgrade() -> None:
    connection = op.get_bind()
    for batch in split_batches(_SQL_FILE.read_text(encoding="utf-8")):
        connection.exec_driver_sql(batch)


def downgrade() -> None:
    connection = op.get_bind()
    connection.exec_driver_sql(
        "IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_agendas_un_responsable') "
        "ALTER TABLE [agendas] DROP CONSTRAINT [CK_agendas_un_responsable]"
    )
    connection.exec_driver_sql(
        "IF EXISTS (SELECT 1 FROM sys.foreign_keys WHERE name = N'FK_agendas_laboratorista') "
        "ALTER TABLE [agendas] DROP CONSTRAINT [FK_agendas_laboratorista]"
    )
    connection.exec_driver_sql(
        "IF COL_LENGTH(N'agendas', N'laboratorista_id') IS NOT NULL "
        "ALTER TABLE [agendas] DROP COLUMN [laboratorista_id]"
    )
