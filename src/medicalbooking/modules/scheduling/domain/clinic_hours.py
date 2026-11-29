"""Clinic hours and the two windows of the day.

Sample collection happens in the morning, until 12:00; medical consultations in the afternoon.
A slot belongs to exactly one window, and a service can only be booked into the window it
belongs to. Branch time is UTC-5 with no daylight saving, as in the rest of the scheduling code.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Any

from medicalbooking.shared.domain.errors import ValidationFailed

BRANCH_TZ = timezone(timedelta(hours=-5))

# The doctor sets any hours inside the clinic day, which ends at 22:00. No daily block limit.
CLINIC_OPENS = time(8, 0)
CLINIC_CLOSES = time(22, 0)

# Franja names are the values stored in servicios_medicos.franja.
MANANA = "MANANA"  # sample collection: from 08:00 until noon
TARDE = "TARDE"  # consultations: from noon until 22:00
FRANJAS: dict[str, tuple[time, time]] = {
    MANANA: (time(8, 0), time(12, 0)),
    TARDE: (time(12, 0), time(22, 0)),
}

WORK_STEP_MINUTES = 15
# The grid: slots are 15 minutes. A service takes its own duracion_min (consultation: 60 minutes,
# so four consecutive slots); the slot is the unit of the grid, not of the appointment.
SLOT_MINUTES = 15


@dataclass(frozen=True)
class WorkBlock:
    """One stretch of work on a weekday (0 = Monday ... 6 = Sunday), in branch time."""

    dia_semana: int
    inicio: time
    fin: time


def franja_of_start(start: time) -> str | None:
    """The window a slot starting at `start` (branch time) belongs to, or None outside both."""
    for name, (opens, closes) in FRANJAS.items():
        if opens <= start < closes:
            return name
    return None


def validate_work_blocks(blocks: Sequence[WorkBlock]) -> None:
    """Refuse a weekly work schedule the clinic cannot take. An empty schedule is allowed."""
    per_day: dict[int, list[WorkBlock]] = {}
    for block in blocks:
        if not 0 <= block.dia_semana <= 6:
            raise ValidationFailed("'dia_semana' must be between 0 (Monday) and 6 (Sunday)")
        if block.inicio >= block.fin:
            raise ValidationFailed("'inicio' must be before 'fin'")
        if block.inicio < CLINIC_OPENS or block.fin > CLINIC_CLOSES:
            raise ValidationFailed("Work hours must be inside the clinic's opening hours")
        if block.inicio.minute % WORK_STEP_MINUTES or block.fin.minute % WORK_STEP_MINUTES:
            raise ValidationFailed("Work hours must start and end on a 15-minute step")
        per_day.setdefault(block.dia_semana, []).append(block)
    for day_blocks in per_day.values():
        ordered = sorted(day_blocks, key=lambda b: b.inicio)
        for earlier, later in zip(ordered, ordered[1:], strict=False):
            if later.inicio < earlier.fin:
                raise ValidationFailed("Work blocks of the same day cannot overlap")


def slot_starts(block: WorkBlock, duration_min: int) -> list[time]:
    """Start times of the slots a work block offers.

    Each slot fits inside one window and inside the block.
    """
    starts: list[time] = []
    first = block.inicio.hour * 60 + block.inicio.minute
    last = block.fin.hour * 60 + block.fin.minute
    minute = first
    while minute + duration_min <= last:
        start = time(minute // 60, minute % 60)
        end_minute = minute + duration_min
        franja = franja_of_start(start)
        if franja is not None:
            closes = FRANJAS[franja][1]
            if end_minute <= closes.hour * 60 + closes.minute:
                starts.append(start)
        minute += duration_min
    return starts


def local_to_utc_naive(day: date, at: time) -> datetime:
    """A branch-time day and time as the naive UTC datetime the database stores."""
    return datetime.combine(day, at, BRANCH_TZ).astimezone(UTC).replace(tzinfo=None)


def declared_hours_payload(
    medico_id: str, vigente_desde: date, blocks: Sequence[WorkBlock]
) -> dict[str, object]:
    """Replica snapshot of one declared week: the whole block set, so a replay replaces the week."""
    ordered = sorted(blocks, key=lambda block: (block.dia_semana, block.inicio))
    return {
        "horario": {"medico_id": medico_id, "vigente_desde": vigente_desde.isoformat()},
        "bloques": [
            {
                "dia_semana": block.dia_semana,
                "inicio": block.inicio.isoformat(),
                "fin": block.fin.isoformat(),
            }
            for block in ordered
        ],
    }


def _canonical_uuid(value: object) -> str:
    """Lowercase canonical UUID text, the form the replicas key on."""
    return str(uuid.UUID(str(value)))


def confirmed_week_payload(
    medico_id: object,
    semana: date,
    confirmado_en: datetime,
    horarios: Sequence[tuple[object, datetime, datetime]],
) -> dict[str, Any]:
    """The replica's view of one confirmed week: its slots (UTC) in start order.

    The week is replaced as a whole, so the payload carries every slot the doctor has in it.
    """
    return {
        "horario_semana": {
            "medico_id": _canonical_uuid(medico_id),
            "semana": semana.isoformat(),
            "confirmado_en": confirmado_en.isoformat(),
            "horarios": [
                {
                    "id": _canonical_uuid(slot_id),
                    "inicio": inicio.isoformat(),
                    "fin": fin.isoformat(),
                }
                for slot_id, inicio, fin in sorted(horarios, key=lambda slot: slot[1])
            ],
        }
    }


def retired_week_payload(medico_id: object, semana: date) -> dict[str, Any]:
    """A week that is no longer confirmed: the replica removes it."""
    return {
        "horario_semana": {
            "medico_id": _canonical_uuid(medico_id),
            "semana": semana.isoformat(),
        }
    }
