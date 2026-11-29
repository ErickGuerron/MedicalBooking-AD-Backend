"""Laboratory attendance on sample collection: attendance only, the day it is collected."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from medicalbooking.modules.identity.application.ports import AccessProfile
from medicalbooking.modules.scheduling.application.ports import SampleStatus
from medicalbooking.modules.scheduling.application.use_cases import SchedulingService
from medicalbooking.shared.domain.errors import Conflict, Forbidden

NOW = datetime(2026, 11, 23, 15, 0, tzinfo=UTC)  # Monday 10:00 branch time


@dataclass
class SampleStore:
    status: SampleStatus = SampleStatus.MARKED
    calls: list = None

    def __post_init__(self) -> None:
        self.calls = []

    def mark_sample_outcome(self, command):
        self.calls.append(command)
        return self.status


def _laboratorist() -> AccessProfile:
    return AccessProfile(
        status="ACTIVO",
        user_id=str(uuid.uuid4()),
        roles=frozenset({"LABORATORISTA"}),
        permissions=frozenset(),
    )


def _service(store: SampleStore) -> SchedulingService:
    return SchedulingService(store=store, clock=lambda: NOW, hold_minutes=15)


def test_a_laboratory_staff_member_records_that_the_patient_came() -> None:
    store = SampleStore()

    _service(store).mark_sample_outcome(_laboratorist(), str(uuid.uuid4()), asistio=True)

    assert store.calls[0].asistio is True


def test_only_laboratory_staff_record_sample_outcomes() -> None:
    store = SampleStore()
    doctor = AccessProfile(
        status="ACTIVO",
        user_id=str(uuid.uuid4()),
        roles=frozenset({"MEDICO"}),
        permissions=frozenset(),
    )

    with pytest.raises(Forbidden):
        _service(store).mark_sample_outcome(doctor, str(uuid.uuid4()), asistio=True)
    assert store.calls == []


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (SampleStatus.NOT_TODAY, Conflict),
        (SampleStatus.NOT_STARTED, Conflict),
        (SampleStatus.STATE_NOT_ALLOWED, Conflict),
        (SampleStatus.NOT_FOUND_OR_FORBIDDEN, Forbidden),
    ],
)
def test_a_refused_sample_outcome_says_why(status, error) -> None:
    store = SampleStore(status=status)

    with pytest.raises(error):
        _service(store).mark_sample_outcome(_laboratorist(), str(uuid.uuid4()), asistio=False)
