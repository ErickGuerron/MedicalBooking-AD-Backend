"""POST /appointments/{id}/no-show: who may mark it, and when it is allowed."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest

from medicalbooking.modules.identity.application.ports import AccessProfile
from medicalbooking.modules.scheduling.application.ports import MarkNoShowCommand, NoShowStatus
from medicalbooking.modules.scheduling.application.use_cases import SchedulingService
from medicalbooking.shared.domain.errors import Conflict, Forbidden
from tests.unit.test_scheduling_service import FakeStore

NOW = datetime(2026, 11, 16, 13, 0, tzinfo=UTC)
CITA = "44444444-4444-4444-8444-444444444444"
DOCTOR = AccessProfile("d", "ACTIVO", frozenset({"MEDICO"}), frozenset({"consultas.abrir"}))
PATIENT = AccessProfile("p", "ACTIVO", frozenset({"PACIENTE"}), frozenset({"citas.reservar"}))


@dataclass
class NoShowStore(FakeStore):
    status: NoShowStatus = NoShowStatus.MARKED
    commands: list[MarkNoShowCommand] = field(default_factory=list)

    def mark_no_show(self, command: MarkNoShowCommand) -> NoShowStatus:
        self.commands.append(command)
        return self.status


def _service(store: NoShowStore) -> SchedulingService:
    return SchedulingService(store=store, clock=lambda: NOW, hold_minutes=15)


def test_the_doctor_marks_a_confirmed_appointment_and_only_confirmed_ones_are_allowed() -> None:
    store = NoShowStore()
    _service(store).mark_no_show(DOCTOR, CITA)

    [command] = store.commands
    assert command.actor_user_id == "d"
    assert command.appointment_id == CITA
    assert command.now == NOW
    assert command.allowed_states == frozenset({"CONFIRMADA"})


def test_a_patient_cannot_mark_a_no_show_and_the_store_is_never_asked() -> None:
    store = NoShowStore()
    with pytest.raises(Forbidden):
        _service(store).mark_no_show(PATIENT, CITA)
    assert store.commands == []


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (NoShowStatus.NOT_FOUND_OR_FORBIDDEN, Forbidden),
        (NoShowStatus.STATE_NOT_ALLOWED, Conflict),
        (NoShowStatus.NOT_STARTED, Conflict),
    ],
)
def test_each_refusal_from_the_store_becomes_its_error(status: NoShowStatus, error: type) -> None:
    with pytest.raises(error):
        _service(NoShowStore(status=status)).mark_no_show(DOCTOR, CITA)
