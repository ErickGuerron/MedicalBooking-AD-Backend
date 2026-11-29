"""Draft lipid references (NCEP ATP III 2001, NHLBI 2011 pediatric). All rows are BORRADOR.

Revision ID: 0052_lipidos_ref_draft
Revises: 0051_agendas_laboratorio
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

from medicalbooking.shared.infrastructure.tsql import split_batches

revision = "0052_lipidos_ref_draft"
down_revision = "0051_agendas_laboratorio"
branch_labels = None
depends_on = None

_SQL_FILE = Path(__file__).resolve().parents[1] / "sql" / "0052_lipidos_ref_draft.sql"


def upgrade() -> None:
    connection = op.get_bind()
    for batch in split_batches(_SQL_FILE.read_text(encoding="utf-8")):
        connection.exec_driver_sql(batch)


def downgrade() -> None:
    # Restores the database exactly as the knowledge bundle digest expects: the knowledge digest
    # covers references, sources and LOINC codes, so a leftover row would refuse every shadow read.
    connection = op.get_bind()
    # By natural key, whatever their state: a reference validated after the upgrade is still a row
    # this revision created, and leaving it would keep the knowledge digest from matching.
    connection.exec_driver_sql(
        "DELETE r FROM [conocimiento_referencias] r "
        "JOIN [conocimiento_analitos] a ON a.[id] = r.[analito_id] "
        "JOIN [conocimiento_fuentes] f ON f.[id] = r.[fuente_id] "
        "WHERE r.[version] = 1 "
        "AND a.[codigo_loinc] IN ('2093-3', '2571-8') "
        "AND f.[codigo] IN ('FUENTE-NCEP-ATP3-2001', 'FUENTE-NHLBI-PEDS-2011')"
    )
    connection.exec_driver_sql(
        "DELETE f FROM [conocimiento_fuentes] f "
        "WHERE f.[codigo] IN ('FUENTE-NCEP-ATP3-2001', 'FUENTE-NHLBI-PEDS-2011') "
        "AND NOT EXISTS (SELECT 1 FROM [conocimiento_referencias] r WHERE r.[fuente_id] = f.[id])"
    )
    connection.exec_driver_sql(
        "UPDATE [conocimiento_analitos] "
        "SET [codigo_loinc] = NULL, [actualizado_en] = SYSUTCDATETIME() "
        "WHERE [nombre] IN (N'Colesterol total', "
        "N'Triglic\u00e9ridos') "
        "AND [codigo_loinc] IN ('2093-3', '2571-8')"
    )
