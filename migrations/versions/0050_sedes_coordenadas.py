"""Optional coordinates for sedes, so the public map can place them.

Revision ID: 0050_sedes_coordenadas
Revises: 0049_horario_semana_confirmada
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

from medicalbooking.shared.infrastructure.tsql import split_batches

revision = "0050_sedes_coordenadas"
down_revision = "0049_horario_semana_confirmada"
branch_labels = None
depends_on = None

_SQL_FILE = Path(__file__).resolve().parents[1] / "sql" / "0050_sedes_coordenadas.sql"


def upgrade() -> None:
    connection = op.get_bind()
    for batch in split_batches(_SQL_FILE.read_text(encoding="utf-8")):
        connection.exec_driver_sql(batch)


def downgrade() -> None:
    connection = op.get_bind()
    connection.exec_driver_sql(
        "IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE name = N'CK_sedes_coordenadas') "
        "ALTER TABLE [sedes] DROP CONSTRAINT [CK_sedes_coordenadas]"
    )
    connection.exec_driver_sql(
        "IF COL_LENGTH(N'sedes', N'longitud') IS NOT NULL "
        "ALTER TABLE [sedes] DROP COLUMN [longitud]"
    )
    connection.exec_driver_sql(
        "IF COL_LENGTH(N'sedes', N'latitud') IS NOT NULL ALTER TABLE [sedes] DROP COLUMN [latitud]"
    )
