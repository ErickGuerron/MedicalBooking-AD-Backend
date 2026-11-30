"""Scheduling use cases against an in-memory store: rules, idempotency and ownership."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from medicalbooking.modules.identity.application.ports import AccessProfile
from medicalbooking.modules.scheduling.application.ports import (
    Appointment,
    ApprovalStatus,
    AvailableSlot,
    CancelCommand,
    CancelOutcome,
    CancelStatus,
    ReserveCommand,
    ReserveOutcome,
    ReserveStatus,
)
from medicalbooking.modules.scheduling.application.use_cases import SchedulingService
from medicalbooking.modules.scheduling.domain.policies import cancellation_window_closed
from medicalbooking.shared.domain.errors import Conflict, Forbidden, NotFound, ValidationFailed

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
FUTURE = NOW + timedelta(days=2)
KEY = "booking-key-0001"


def _id() -> str:
    return str(uuid.uuid4())


def _actor(*, permissions=frozenset({"citas.reservar"}), user_id=None) -> AccessProfile:
    return AccessProfile(
        user_id=user_id or _id(),
        status="ACTIVO",
        roles=frozenset({"PACIENTE"}),
        permissions=permissions,
    )


@dataclass
class FakeStore:
    """In-memory stand-in for the SQL adapter, honouring the same contract."""

    slots: dict[str, datetime] = field(default_factory=dict)
    services: set[str] = field(default_factory=set)
    patients: set[str] = field(default_factory=set)  # user ids with a patient profile
    appointments: dict[str, Appointment] = field(default_factory=dict)
    reserve_calls: int = 0
    taken: set[str] = field(default_factory=set)
    slot_id: str = ""
    window_closed: bool = False
    franjas: dict = field(default_factory=dict)  # servicio id -> MANANA or TARDE
    late_cancellations: int = 0

    def late_cancellations_since(self, patient_user_id, *, since, notice_hours):
        return self.late_cancellations

    def list_available(
        self,
        start,
        end,
        medico_id,
        limit,
        especialidad_id=None,
        franja=None,
        now=None,
        duracion_min=None,
        sede_id=None,
    ):
        return [
            AvailableSlot(horario_id=sid, medico_id="medico", inicio_utc=ini, fin_utc=ini)
            for sid, ini in sorted(self.slots.items(), key=lambda item: item[1])
            if start <= ini < end and sid not in self.taken
        ][:limit]

    def find_slot(self, horario_id):
        if horario_id not in self.slots:
            return None
        return self.slots[horario_id]

    def service_is_active(self, servicio_id):
        return servicio_id in self.services

    def service_franja(self, servicio_id):
        return self.franjas.get(servicio_id)

    def service_duration(self, servicio_id):
        return None

    def find_appointment_by_key(self, key):
        return next((a for a in self.appointments.values() if a.key == key), None)

    def reserve(self, command: ReserveCommand) -> ReserveOutcome:
        self.reserve_calls += 1
        if command.patient_user_id not in self.patients:
            return ReserveOutcome(ReserveStatus.NO_PATIENT_PROFILE, None)
        if command.horario_id in self.taken:
            return ReserveOutcome(ReserveStatus.SLOT_UNAVAILABLE, None)
        self.taken.add(command.horario_id)
        appointment = Appointment(
            id=_id(),
            key=command.key,
            patient_user_id=command.patient_user_id,
            horario_id=command.horario_id,
            servicio_id=command.servicio_id,
            estado="PENDIENTE_PAGO",
            motivo=command.motivo,
            expiracion_reserva=command.hold_until,
        )
        self.appointments[appointment.id] = appointment
        return ReserveOutcome(ReserveStatus.CREATED, appointment)

    def cancel(self, command: CancelCommand) -> CancelOutcome:
        appointment = self.appointments.get(command.appointment_id)
        if appointment is None or appointment.patient_user_id != command.actor_user_id:
            return CancelOutcome(CancelStatus.NOT_FOUND_OR_FORBIDDEN, None)
        if appointment.estado not in ("PENDIENTE_PAGO", "CONFIRMADA"):
            return CancelOutcome(CancelStatus.NOT_CANCELLABLE, None)
        if self.window_closed:
            return CancelOutcome(CancelStatus.WINDOW_CLOSED, None)
        cancelled = Appointment(**{**appointment.__dict__, "estado": "CANCELADA"})
        self.appointments[cancelled.id] = cancelled
        self.taken.discard(cancelled.horario_id)
        return CancelOutcome(CancelStatus.CANCELLED, cancelled)

    def expire_overdue_holds(self, now, limit):
        overdue = [
            a
            for a in self.appointments.values()
            if a.estado == "PENDIENTE_PAGO" and a.expiracion_reserva <= now
        ][:limit]
        for appointment in overdue:
            expired = Appointment(**{**appointment.__dict__, "estado": "EXPIRADA"})
            self.appointments[expired.id] = expired
            self.taken.discard(expired.horario_id)
        return len(overdue)

    def list_admin_appointments(self, estado, limit, offset, medico_registro=None):
        return []


@pytest.fixture
def store() -> FakeStore:
    fake = FakeStore(slot_id=_id())
    fake.slots[fake.slot_id] = FUTURE
    fake.services.add("servicio-activo")
    return fake


@pytest.fixture
def patient(store: FakeStore) -> AccessProfile:
    actor = _actor()
    store.patients.add(actor.user_id)
    return actor


def _service(store: FakeStore) -> SchedulingService:
    return SchedulingService(store=store, clock=lambda: NOW, hold_minutes=15)


def _book(service, actor, store, **overrides):
    values = {
        "idempotency_key": KEY,
        "horario_id": store.slot_id,
        "servicio_id": "servicio-activo",
        "motivo": None,
    }
    values.update(overrides)
    return service.book(actor, **values)


# ---------- availability ----------


def test_availability_lists_only_free_slots_inside_the_window(store, patient) -> None:
    service = _service(store)
    start, end = NOW, NOW + timedelta(days=7)

    assert len(service.list_availability(patient, start, end)) == 1

    _book(service, patient, store)
    assert service.list_availability(patient, start, end) == []


def test_availability_rejects_windows_longer_than_31_days(store, patient) -> None:
    with pytest.raises(ValidationFailed):
        _service(store).list_availability(patient, NOW, NOW + timedelta(days=32))


def test_availability_rejects_empty_or_reversed_windows(store, patient) -> None:
    with pytest.raises(ValidationFailed):
        _service(store).list_availability(patient, NOW, NOW)


def test_availability_requires_the_booking_permission(store) -> None:
    outsider = _actor(permissions=frozenset())

    with pytest.raises(Forbidden):
        _service(store).list_availability(outsider, NOW, NOW + timedelta(days=1))


# ---------- booking ----------


@pytest.mark.parametrize("bad_key", ["", "short", "has spaces in it!", "x" * 101])
def test_booking_rejects_missing_or_malformed_idempotency_keys(store, patient, bad_key) -> None:
    with pytest.raises(ValidationFailed):
        _book(_service(store), patient, store, idempotency_key=bad_key)


def test_booking_rejects_unknown_slots(store, patient) -> None:
    with pytest.raises(NotFound):
        _book(_service(store), patient, store, horario_id=_id())


def test_booking_rejects_slots_already_in_the_past(store, patient) -> None:
    past = _id()
    store.slots[past] = NOW - timedelta(minutes=1)

    with pytest.raises(ValidationFailed):
        _book(_service(store), patient, store, horario_id=past)


def test_booking_rejects_inactive_or_unknown_services(store, patient) -> None:
    with pytest.raises(NotFound):
        _book(_service(store), patient, store, servicio_id="servicio-inexistente")


def test_booking_without_patient_profile_is_forbidden(store) -> None:
    stranger = _actor()  # has the permission but no patient record

    with pytest.raises(Forbidden):
        _book(_service(store), stranger, store)


def test_booking_creates_one_pending_appointment_with_a_hold(store, patient) -> None:
    result = _book(_service(store), patient, store)

    assert result.replayed is False
    assert result.appointment.estado == "PENDIENTE_PAGO"
    assert result.appointment.expiracion_reserva == NOW + timedelta(minutes=15)


def test_same_key_and_same_request_replays_without_a_second_reservation(store, patient) -> None:
    service = _service(store)
    first = _book(service, patient, store)

    second = _book(service, patient, store)

    assert second.replayed is True
    assert second.appointment.id == first.appointment.id
    assert store.reserve_calls == 1


def test_same_key_with_a_different_request_is_rejected(store, patient) -> None:
    service = _service(store)
    _book(service, patient, store)
    other_slot = _id()
    store.slots[other_slot] = FUTURE

    with pytest.raises(Conflict):
        _book(service, patient, store, horario_id=other_slot)


def test_competing_booking_for_a_taken_slot_conflicts(store, patient) -> None:
    service = _service(store)
    _book(service, patient, store)
    rival = _actor()
    store.patients.add(rival.user_id)

    with pytest.raises(Conflict):
        _book(service, rival, store, idempotency_key="another-key-0002")


# ---------- cancellation ----------


def test_patient_cancels_own_appointment_and_frees_the_slot(store, patient) -> None:
    service = _service(store)
    booked = _book(service, patient, store).appointment

    cancelled = service.cancel(patient, booked.id)

    assert cancelled.estado == "CANCELADA"
    assert store.slot_id not in store.taken


def test_cancelling_someone_elses_appointment_is_forbidden(store, patient) -> None:
    booked = _book(_service(store), patient, store).appointment
    other = _actor()
    store.patients.add(other.user_id)

    with pytest.raises(Forbidden):
        _service(store).cancel(other, booked.id)


def test_missing_and_forbidden_appointments_look_identical(store, patient) -> None:
    other = _actor()
    store.patients.add(other.user_id)
    with pytest.raises(Forbidden) as missing:
        _service(store).cancel(patient, _id())
    booked = _book(_service(store), patient, store).appointment
    with pytest.raises(Forbidden) as forbidden:
        _service(store).cancel(other, booked.id)

    assert missing.value.detail == forbidden.value.detail


def test_the_cancellation_window_closes_one_hour_after_the_start() -> None:
    start = datetime(2026, 11, 22, 14, 0, tzinfo=UTC)

    assert not cancellation_window_closed(start, start + timedelta(minutes=60))
    assert cancellation_window_closed(start, start + timedelta(minutes=61))


def test_cancelling_after_the_window_conflicts(store, patient) -> None:
    service = _service(store)
    booked = _book(service, patient, store).appointment
    store.window_closed = True

    with pytest.raises(Conflict):
        service.cancel(patient, booked.id)


def test_an_approval_after_the_window_conflicts() -> None:
    class ClosedWindowStore:
        def approve_doctor_cancellation(self, *args):
            return ApprovalStatus.WINDOW_CLOSED

    service = SchedulingService(store=ClosedWindowStore(), clock=lambda: NOW, hold_minutes=15)
    admin = _actor(permissions=frozenset({"citas.revisar_cancelaciones"}))

    with pytest.raises(Conflict):
        service.approve_doctor_cancellation(admin, _id(), motivo="Cubre la guardia")


# ---------- franjas: sample collection in the morning, consultations in the afternoon ----------

MORNING = datetime(2026, 11, 3, 13, 0, tzinfo=UTC)  # 08:00 branch time
AFTERNOON = datetime(2026, 11, 3, 17, 0, tzinfo=UTC)  # 12:00 branch time


def test_a_consultation_books_into_the_morning_window(store, patient) -> None:
    store.franjas["servicio-activo"] = "TARDE"
    store.slots["manana"] = MORNING

    result = _service(store).book(
        patient,
        idempotency_key=KEY,
        horario_id="manana",
        servicio_id="servicio-activo",
        motivo=None,
    )

    assert result.appointment.estado == "PENDIENTE_PAGO"


def test_sample_collection_cannot_be_booked_in_the_afternoon(store, patient) -> None:
    store.franjas["servicio-activo"] = "MANANA"
    store.slots["tarde"] = AFTERNOON

    with pytest.raises(ValidationFailed):
        _service(store).book(
            patient,
            idempotency_key=KEY,
            horario_id="tarde",
            servicio_id="servicio-activo",
            motivo=None,
        )


def test_a_consultation_books_into_the_afternoon_window(store, patient) -> None:
    store.franjas["servicio-activo"] = "TARDE"
    store.slots["tarde"] = AFTERNOON

    result = _service(store).book(
        patient,
        idempotency_key=KEY,
        horario_id="tarde",
        servicio_id="servicio-activo",
        motivo=None,
    )

    assert result.appointment.estado == "PENDIENTE_PAGO"


def test_cancelling_twice_conflicts(store, patient) -> None:
    service = _service(store)
    booked = _book(service, patient, store).appointment
    service.cancel(patient, booked.id)

    with pytest.raises(Conflict):
        service.cancel(patient, booked.id)


# ---------- hold expiration (E4) ----------


def _expiring_service(store: FakeStore, now: datetime, batch_size: int = 100) -> SchedulingService:
    return SchedulingService(
        store=store, clock=lambda: now, hold_minutes=15, expiry_batch_size=batch_size
    )


def test_expired_hold_is_released_and_its_slot_becomes_bookable_again(store, patient) -> None:
    booked = _book(_service(store), patient, store).appointment

    expired = _expiring_service(store, NOW + timedelta(minutes=16)).expire_overdue_holds()

    assert expired == 1
    assert store.appointments[booked.id].estado == "EXPIRADA"
    assert store.slot_id not in store.taken


def test_holds_that_are_not_yet_due_are_kept(store, patient) -> None:
    booked = _book(_service(store), patient, store).appointment

    expired = _expiring_service(store, NOW + timedelta(minutes=14)).expire_overdue_holds()

    assert expired == 0
    assert store.appointments[booked.id].estado == "PENDIENTE_PAGO"


def test_expiration_processes_every_overdue_hold_across_batches(store, patient) -> None:
    service = _service(store)
    for index in range(5):
        extra_slot = _id()
        store.slots[extra_slot] = FUTURE + timedelta(hours=index)
        _book(
            service, patient, store, horario_id=extra_slot, idempotency_key=f"batch-key-{index:04d}"
        )

    expired = _expiring_service(
        store, NOW + timedelta(hours=1), batch_size=2
    ).expire_overdue_holds()

    assert expired == 5


def test_running_expiration_twice_is_a_no_op_the_second_time(store, patient) -> None:
    _book(_service(store), patient, store)
    later = _expiring_service(store, NOW + timedelta(hours=1))

    assert later.expire_overdue_holds() == 1
    assert later.expire_overdue_holds() == 0


def test_patient_with_three_late_cancellations_cannot_book(store, patient) -> None:
    store.late_cancellations = 3

    with pytest.raises(Forbidden):
        _book(_service(store), patient, store)
    assert store.reserve_calls == 0


def test_two_late_cancellations_still_allow_booking(store, patient) -> None:
    store.late_cancellations = 2

    assert _book(_service(store), patient, store).replayed is False


@pytest.mark.parametrize(("minute", "fits"), [(30, True), (45, False)])
def test_a_twenty_minute_sample_must_end_by_noon(store, patient, minute, fits) -> None:
    store.franjas["servicio-activo"] = "MANANA"
    store.service_duration = lambda servicio_id: 20
    store.slots["tarde-manana"] = datetime(2026, 11, 3, 16, minute, tzinfo=UTC)  # 11:xx branch

    def book():
        return _book(_service(store), patient, store, horario_id="tarde-manana")

    if fits:
        assert book().appointment.estado == "PENDIENTE_PAGO"
    else:
        with pytest.raises(ValidationFailed):
            book()


# ---------- booking lead time and payment window ----------


def _service_with_lead(store: FakeStore, minutes: int) -> SchedulingService:
    return SchedulingService(
        store=store, clock=lambda: NOW, hold_minutes=15, min_lead_minutes=minutes
    )


def test_booking_inside_the_lead_time_is_rejected_without_reserving(store, patient) -> None:
    soon = _id()
    store.slots[soon] = NOW + timedelta(minutes=10)

    with pytest.raises(ValidationFailed, match="15 minutes"):
        _book(_service_with_lead(store, 15), patient, store, horario_id=soon)
    assert store.reserve_calls == 0


def test_booking_exactly_at_the_lead_time_is_rejected(store, patient) -> None:
    edge = _id()
    store.slots[edge] = NOW + timedelta(minutes=15)

    with pytest.raises(ValidationFailed):
        _book(_service_with_lead(store, 15), patient, store, horario_id=edge)


def test_booking_after_the_lead_time_is_accepted(store, patient) -> None:
    later = _id()
    store.slots[later] = NOW + timedelta(minutes=20)

    result = _book(_service_with_lead(store, 15), patient, store, horario_id=later)

    assert result.appointment.estado == "PENDIENTE_PAGO"


def test_availability_hides_slots_inside_the_lead_time(store, patient) -> None:
    soon, later = _id(), _id()
    store.slots[soon] = NOW + timedelta(minutes=10)
    store.slots[later] = NOW + timedelta(minutes=30)

    offered = _service_with_lead(store, 15).list_availability(patient, NOW, NOW + timedelta(days=7))

    ids = {slot.horario_id for slot in offered}
    assert later in ids and store.slot_id in ids
    assert soon not in ids


def test_without_lead_time_a_slot_can_be_booked_until_it_starts(store, patient) -> None:
    soon = _id()
    store.slots[soon] = NOW + timedelta(minutes=1)

    result = _book(_service(store), patient, store, horario_id=soon)

    assert result.appointment.estado == "PENDIENTE_PAGO"


def test_the_payment_window_never_outlives_the_slot(store, patient) -> None:
    soon = _id()
    start = NOW + timedelta(minutes=5)
    store.slots[soon] = start

    result = _book(_service(store), patient, store, horario_id=soon)

    assert result.appointment.expiracion_reserva == start


def test_a_hold_that_ends_at_the_slot_start_is_released_then(store, patient) -> None:
    soon = _id()
    start = NOW + timedelta(minutes=5)
    store.slots[soon] = start
    _book(_service(store), patient, store, horario_id=soon)

    released = SchedulingService(store=store, clock=lambda: start, hold_minutes=15)

    assert released.expire_overdue_holds() == 1


def test_the_payment_window_closes_the_lead_time_before_the_slot(store, patient) -> None:
    later = _id()
    start = NOW + timedelta(minutes=20)
    store.slots[later] = start

    result = _book(_service_with_lead(store, 15), patient, store, horario_id=later)

    assert result.appointment.expiracion_reserva == start - timedelta(minutes=15)


def test_a_far_slot_keeps_the_full_payment_hold(store, patient) -> None:
    result = _book(_service_with_lead(store, 15), patient, store)

    assert result.appointment.expiracion_reserva == NOW + timedelta(minutes=15)
