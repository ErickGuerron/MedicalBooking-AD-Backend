"""Emit the replica event for every week that is already confirmed (run once after deploy).

Weeks confirmed before the event existed have no horario_semana.confirmada in the outbox, so the
replicas would not show them. This worker appends one event per confirmed week, one transaction
per week; the outbox dispatcher delivers them. Running it again is harmless: the replicas keep the
newest version of each week.

    uv run python -m medicalbooking.workers.backfill_horario_semana

Required settings: SQLSERVER_* only. Only counts are printed, never connection strings.
"""

from __future__ import annotations

import logging
import sys
from datetime import UTC, datetime

from sqlalchemy import text

from medicalbooking.config import Settings
from medicalbooking.modules.scheduling.infrastructure.repositories import (
    append_confirmed_week_event,
)
from medicalbooking.shared.infrastructure.database import create_database_engine

logger = logging.getLogger(__name__)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = Settings()
    try:
        engine = create_database_engine(settings)
    except Exception as error:
        logger.error("backfill failed to connect: %s", type(error).__name__)
        return 1

    try:
        with engine.connect() as conn:
            weeks = conn.execute(
                text("SELECT medico_id, semana FROM horarios_semana_confirmada ORDER BY semana")
            ).all()
        now = datetime.now(UTC)
        for medico_id, semana in weeks:
            with engine.begin() as conn:
                append_confirmed_week_event(conn, str(medico_id), semana, now)
    except Exception as error:
        # The driver message may carry connection data: log the error type only.
        logger.error(
            "backfill failed after %s weeks: %s",
            len(weeks) if "weeks" in locals() else 0,
            type(error).__name__,
        )
        return 1
    finally:
        engine.dispose()
    print(f"horario_semana backfill events={len(weeks)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
