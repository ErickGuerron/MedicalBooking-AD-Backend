"""Doctor work hours and slot generation rules (unit, in-memory store)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

import pytest

from medicalbooking.modules.identity.application.ports import AccessProfile
from medicalbooking.modules.scheduling.application.ports import DoctorProfile
from medicalbooking.modules.scheduling.application.work_hours import (
    HORARIO_CON_CITAS,
    WorkHoursService,
)
from medicalbooking.modules.scheduling.domain.clinic_hours import BRANCH_TZ, WorkBlock
from medicalbooking.modules.scheduling.domain.policies import (
    PERM_DECLARE_HOURS,
    PERM_GENERATE_SLOTS,
)
from medicalbooking.shared.domain.errors import Conflict, Forbidden, NotFound, ValidationFailed

# Monday 23 November 2026, 07:00 branch time (12:00 UTC): the clinic has not opened yet.
NOW = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
MONDAY = date(2026, 11, 23)
CONSULTORIO = str(uuid.uuid4())


@dataclass
class FakeHoursStore:
    doctors_by_user: dict[str, DoctorProfile] = field(default_factory=dict)
    doctors: dict[str, DoctorProfile] = field(default_factory=dict)
    # Hours declared without dates: in force on any day.
    blocks: dict[str, list[WorkBlock]] = field(default_factory=dict)
    # Dated versions of the hours: medico -> {effective day: blocks}.
    versions: dict[str, dict[date, list[WorkBlock]]] = field(default_factory=dict)
    last_effective: date | None = None
    consultorios: set[str] = field(default_factory=set)
    slots: set[tuple[str, datetime]] = field(default_factory=set)
    # Slots with an appointment record: (medico, UTC start).
    booked: set[tuple[str, datetime]] = field(default_factory=set)
    # Weeks whose slots the administrator generated: (medico, Monday).
    confirmed: set[tuple[str, date]] = field(default_factory=set)
    # Users with the LABORATORISTA role.
    laboratorists: set[str] = field(default_factory=set)
    audit: list = field(default_factory=list)

    def doctor_profile_for_user(self, user_id):
        return self.doctors_by_user.get(user_id)

    def doctor_profile_by_id(self, medico_id):
        return self.doctors.get(medico_id)

    def get_work_blocks(self, medico_id, on):
        if medico_id in self.versions:
            effective = [day for day in self.versions[medico_id] if day <= on]
            return list(self.versions[medico_id][max(effective)]) if effective else []
        return list(self.blocks.get(medico_id, []))

    def list_consultorios(self):
        return []

    def declared_hours_exist(self, medico_id):
        return medico_id in self.blocks or medico_id in self.versions

    def replace_work_blocks(self, medico_id, blocks, effective_from, now):
        self.versions.setdefault(medico_id, {})[effective_from] = list(blocks)
        self.last_effective = effective_from
        self.confirmed.discard((medico_id, effective_from))

    def week_confirmed(self, medico_id, semana):
        return (medico_id, semana) in self.confirmed

    def confirm_week(self, medico_id, semana, now):
        self.confirmed.add((medico_id, semana))

    def consultorio_is_active(self, consultorio_id):
        return consultorio_id in self.consultorios

    def insert_generated_slots(self, medico_id, consultorio_id, desde, hasta, slots):
        created = 0
        for start, _end in slots:
            if (medico_id, start) not in self.slots:
                self.slots.add((medico_id, start))
                created += 1
        return created, len(slots) - created

    def laboratorist_exists(self, usuario_id):
        return usuario_id in self.laboratorists

    def insert_laboratory_slots(self, laboratorista_id, consultorio_id, desde, hasta, slots):
        if self.laboratory_starts_taken(laboratorista_id, [start for start, _ in slots]):
            return None
        return self.insert_generated_slots(laboratorista_id, consultorio_id, desde, hasta, slots)

    def laboratory_starts_taken(self, laboratorista_id, starts):
        others = self.laboratorists - {laboratorista_id}
        return {start for start in starts for other in others if (other, start) in self.slots}

    def unconfirm_week(self, medico_id, semana, now=None):
        self.confirmed.discard((medico_id, semana))

    def version_starts_on(self, medico_id, day):
        return day in self.versions.get(medico_id, {})

    def slot_starts_with_history(self, medico_id, since):
        return {start for (medico, start) in self.booked if medico == medico_id and start >= since}

    def delete_slots(self, medico_id, starts):
        for start in starts:
            if (medico_id, start) in self.slots and (medico_id, start) not in self.booked:
                self.slots.discard((medico_id, start))

    def record_audit(self, event):
        self.audit.append(event)


def _doctor(store: FakeHoursStore, *, activo: bool = True, duration: int = 30) -> DoctorProfile:
    medico = DoctorProfile(medico_id=str(uuid.uuid4()), duracion_cita_min=duration, activo=activo)
    store.doctors[medico.medico_id] = medico
    store.consultorios.add(CONSULTORIO)
    return medico


def _doctor_user(store: FakeHoursStore, medico: DoctorProfile) -> AccessProfile:
    user = str(uuid.uuid4())
    store.doctors_by_user[user] = medico
    return AccessProfile(
        status="ACTIVO",
        user_id=user,
        roles=frozenset({"MEDICO"}),
        permissions=frozenset({PERM_DECLARE_HOURS}),
    )


def _admin() -> AccessProfile:
    return AccessProfile(
        status="ACTIVO",
        user_id=str(uuid.uuid4()),
        roles=frozenset({"ADMINISTRADOR"}),
        permissions=frozenset({PERM_GENERATE_SLOTS}),
    )


def _service(store: FakeHoursStore) -> WorkHoursService:
    return WorkHoursService(store=store, clock=lambda: NOW)


def _block(day: int, start: str, end: str) -> WorkBlock:
    h1, m1 = map(int, start.split(":"))
    h2, m2 = map(int, end.split(":"))
    return WorkBlock(dia_semana=day, inicio=time(h1, m1), fin=time(h2, m2))


# ---------- the doctor declares the hours of work ----------


def test_a_doctor_declares_the_hours_they_work() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    doctor = _doctor_user(store, medico)

    _service(store).set_my_work_hours(
        doctor, [_block(0, "08:00", "10:00"), _block(0, "12:00", "17:00")]
    )

    assert store.get_work_blocks(medico.medico_id, date(2026, 11, 30)) == [
        _block(0, "08:00", "10:00"),
        _block(0, "12:00", "17:00"),
    ]
    assert store.audit and store.audit[-1].accion == "declarar_horario"


def test_declared_hours_outside_the_clinic_are_refused() -> None:
    store = FakeHoursStore()
    doctor = _doctor_user(store, _doctor(store))

    with pytest.raises(ValidationFailed):
        _service(store).set_my_work_hours(doctor, [_block(0, "07:00", "09:00")])


def test_only_a_doctor_declares_their_own_hours() -> None:
    store = FakeHoursStore()
    stranger = AccessProfile(
        status="ACTIVO",
        user_id=str(uuid.uuid4()),
        roles=frozenset({"PACIENTE"}),
        permissions=frozenset({PERM_DECLARE_HOURS}),
    )

    with pytest.raises(Forbidden):
        _service(store).set_my_work_hours(stranger, [_block(0, "08:00", "09:00")])


def test_an_administrator_cannot_declare_hours_for_a_doctor() -> None:
    store = FakeHoursStore()
    _doctor(store)

    with pytest.raises(Forbidden):
        _service(store).set_my_work_hours(_admin(), [_block(0, "08:00", "09:00")])


# ---------- the administrator plans and creates a week of one-hour slots ----------

NEXT_MONDAY = date(2026, 11, 30)


def test_a_doctor_is_offered_slots_in_the_morning_and_the_afternoon() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    store.blocks[medico.medico_id] = [_block(0, "08:00", "10:30"), _block(0, "12:00", "13:00")]

    proposal = _service(store).propose_week(_admin(), medico.medico_id, MONDAY)

    utc_minutes = [
        item.inicio_utc.astimezone(UTC).hour * 60 + item.inicio_utc.minute for item in proposal
    ]
    # 08:00-10:15 (UTC 13:00-15:15) then 12:00-12:45 (UTC 17:00-17:45), 15-minute steps.
    assert utc_minutes == [780 + 15 * i for i in range(10)] + [1020 + 15 * i for i in range(4)]
    assert [item.franja for item in proposal] == ["MANANA"] * 10 + ["TARDE"] * 4
    assert all(item.fin_utc - item.inicio_utc == timedelta(minutes=15) for item in proposal)


def test_a_morning_block_gives_a_doctor_morning_slots() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    store.blocks[medico.medico_id] = [_block(0, "09:00", "12:00")]

    proposal = _service(store).propose_week(_admin(), medico.medico_id, MONDAY)

    assert len(proposal) == 12
    assert {item.franja for item in proposal} == {"MANANA"}


def test_a_slot_that_already_started_is_not_proposed() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    store.blocks[medico.medico_id] = [_block(0, "14:00", "15:00")]
    # The clock says 14:20 branch time on Monday: the 14:00 and 14:15 steps have started.
    service = WorkHoursService(
        store=store, clock=lambda: datetime(2026, 11, 23, 19, 20, tzinfo=UTC)
    )

    proposal = service.propose_week(_admin(), medico.medico_id, MONDAY)

    assert [
        item.inicio_utc.astimezone(UTC).hour * 60 + item.inicio_utc.minute for item in proposal
    ] == [1170, 1185]


def test_a_doctor_without_declared_hours_cannot_be_scheduled() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)

    with pytest.raises(Conflict):
        _service(store).propose_week(_admin(), medico.medico_id, MONDAY)


def test_a_week_starts_on_monday_and_cannot_be_long_past_or_too_far_ahead() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    store.blocks[medico.medico_id] = [_block(0, "08:00", "09:00")]
    service = _service(store)

    with pytest.raises(ValidationFailed):
        service.propose_week(_admin(), medico.medico_id, date(2026, 11, 24))  # a Tuesday
    with pytest.raises(ValidationFailed):
        service.propose_week(_admin(), medico.medico_id, date(2026, 11, 16))  # already over
    with pytest.raises(ValidationFailed):
        service.propose_week(_admin(), medico.medico_id, MONDAY + timedelta(weeks=13))


def test_the_current_week_can_still_be_planned() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    store.blocks[medico.medico_id] = [_block(0, "12:00", "13:00")]

    proposal = _service(store).propose_week(_admin(), medico.medico_id, MONDAY)

    assert len(proposal) == 4


def test_an_unknown_or_inactive_doctor_is_not_found() -> None:
    store = FakeHoursStore()
    inactive = _doctor(store, activo=False)
    store.blocks[inactive.medico_id] = [_block(0, "08:00", "09:00")]

    with pytest.raises(NotFound):
        _service(store).propose_week(_admin(), str(uuid.uuid4()), MONDAY)
    with pytest.raises(NotFound):
        _service(store).propose_week(_admin(), inactive.medico_id, MONDAY)


def test_generation_creates_the_week_and_is_idempotent() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    store.blocks[medico.medico_id] = [_block(0, "12:00", "13:00"), _block(2, "12:00", "13:00")]
    service = _service(store)

    first = service.generate_week(_admin(), medico.medico_id, CONSULTORIO, MONDAY)
    second = service.generate_week(_admin(), medico.medico_id, CONSULTORIO, MONDAY)

    assert first == (8, 0)
    assert second == (0, 8)


def test_generation_needs_an_active_consultorio() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    store.blocks[medico.medico_id] = [_block(0, "08:00", "09:00")]

    with pytest.raises(NotFound):
        _service(store).generate_week(_admin(), medico.medico_id, str(uuid.uuid4()), MONDAY)


def test_only_an_administrator_generates_slots() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    store.blocks[medico.medico_id] = [_block(0, "08:00", "09:00")]
    doctor = _doctor_user(store, medico)

    with pytest.raises(Forbidden):
        _service(store).generate_week(doctor, medico.medico_id, CONSULTORIO, MONDAY)


def test_the_administrator_reads_the_hours_a_doctor_declared() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    store.blocks[medico.medico_id] = [_block(0, "08:00", "10:00")]

    assert _service(store).doctor_work_hours(_admin(), medico.medico_id).actual == (
        _block(0, "08:00", "10:00"),
    )


def test_a_change_applies_from_next_monday_and_never_reaches_the_week_in_progress() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    doctor = _doctor_user(store, medico)
    # The clock is Monday 23 November 2026: the week in progress started on the 23rd.
    store.versions[medico.medico_id] = {date(1900, 1, 1): [_block(0, "08:00", "10:00")]}

    hours = _service(store).set_my_work_hours(doctor, [_block(0, "14:00", "16:00")])

    assert store.last_effective == date(2026, 11, 30)
    assert hours.vigente_desde == date(2026, 11, 30)
    assert hours.actual == (_block(0, "08:00", "10:00"),)
    assert hours.proximo == (_block(0, "14:00", "16:00"),)


def test_the_planned_week_keeps_the_hours_it_was_planned_with() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    store.versions[medico.medico_id] = {date(1900, 1, 1): [_block(0, "12:00", "13:00")]}
    store.versions[medico.medico_id][date(2026, 11, 30)] = [_block(0, "14:00", "15:00")]

    current = _service(store).propose_week(_admin(), medico.medico_id, MONDAY)
    following = _service(store).propose_week(_admin(), medico.medico_id, date(2026, 11, 30))

    assert [item.inicio_utc.astimezone(UTC).hour for item in current] == [17] * 4
    assert [item.inicio_utc.astimezone(UTC).hour for item in following] == [19] * 4


# ---------- the administrator confirms a week by generating its slots ----------


def test_next_week_is_confirmed_only_once_the_administrator_generates_it() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    doctor = _doctor_user(store, medico)
    service = _service(store)
    service.set_my_work_hours(doctor, [_block(0, "08:00", "10:00")])
    next_week = date(2026, 11, 30)

    assert service.get_my_work_hours(doctor).proximo_confirmado is False

    service.generate_week(_admin(), medico.medico_id, CONSULTORIO, next_week)

    assert service.get_my_work_hours(doctor).proximo_confirmado is True


def test_changing_a_confirmed_week_un_confirms_it_until_it_is_generated_again() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    doctor = _doctor_user(store, medico)
    service = _service(store)
    next_week = date(2026, 11, 30)
    service.set_my_work_hours(doctor, [_block(0, "08:00", "10:00")])
    service.generate_week(_admin(), medico.medico_id, CONSULTORIO, next_week)

    hours = service.set_my_work_hours(doctor, [_block(0, "14:00", "16:00")])

    assert hours.proximo_confirmado is False
    assert service.generate_week(_admin(), medico.medico_id, CONSULTORIO, next_week) == (8, 0)
    assert service.get_my_work_hours(doctor).proximo_confirmado is True


def test_a_week_without_declared_hours_is_not_confirmed_by_generating_it_elsewhere() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    doctor = _doctor_user(store, medico)
    service = _service(store)
    service.set_my_work_hours(doctor, [_block(0, "08:00", "10:00")])
    service.generate_week(_admin(), medico.medico_id, CONSULTORIO, date(2026, 11, 23))

    assert service.get_my_work_hours(doctor).proximo_confirmado is False


# ---------- the doctor changes the week in progress, two hours ahead ----------

# Wednesday 25 November 2026, 12:30 branch time (17:30 UTC): the cutoff is 14:30.
WEDNESDAY_NOW = datetime(2026, 11, 25, 17, 30, tzinfo=UTC)
WEDNESDAY = date(2026, 11, 25)
WEEK_MONDAY = date(2026, 11, 23)


def _at_wednesday_1230(store: FakeHoursStore) -> WorkHoursService:
    return WorkHoursService(store=store, clock=lambda: WEDNESDAY_NOW)


def _branch_start(day: date, hour: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=BRANCH_TZ).astimezone(UTC)


def test_the_week_in_progress_changes_from_today_and_next_week_keeps_its_hours() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    doctor = _doctor_user(store, medico)
    store.blocks[medico.medico_id] = [_block(0, "12:00", "17:00"), _block(2, "15:00", "17:00")]

    _at_wednesday_1230(store).set_current_week_hours(
        doctor,
        [_block(0, "12:00", "17:00"), _block(2, "15:00", "17:00"), _block(4, "12:00", "13:00")],
    )

    assert store.get_work_blocks(medico.medico_id, WEDNESDAY) == [
        _block(0, "12:00", "17:00"),
        _block(2, "15:00", "17:00"),
        _block(4, "12:00", "13:00"),
    ]
    assert store.get_work_blocks(medico.medico_id, NEXT_MONDAY) == [
        _block(0, "12:00", "17:00"),
        _block(2, "15:00", "17:00"),
    ]


def test_hours_starting_within_two_hours_cannot_change() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    doctor = _doctor_user(store, medico)
    store.blocks[medico.medico_id] = [_block(2, "14:00", "16:00")]

    # The 14:00 slot starts before the 14:30 cutoff: removing it is refused.
    with pytest.raises(ValidationFailed):
        _at_wednesday_1230(store).set_current_week_hours(doctor, [_block(2, "15:00", "16:00")])


def test_a_removed_hour_with_an_appointment_is_refused() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    doctor = _doctor_user(store, medico)
    store.blocks[medico.medico_id] = [_block(2, "15:00", "17:00")]
    store.slots.add((medico.medico_id, _branch_start(WEDNESDAY, 16)))
    store.booked.add((medico.medico_id, _branch_start(WEDNESDAY, 16)))

    with pytest.raises(Conflict) as refused:
        _at_wednesday_1230(store).set_current_week_hours(doctor, [_block(2, "15:00", "16:00")])
    assert refused.value.code == HORARIO_CON_CITAS


def test_free_slots_of_removed_hours_are_deleted_and_the_week_is_unconfirmed() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    doctor = _doctor_user(store, medico)
    store.blocks[medico.medico_id] = [_block(2, "15:00", "17:00")]
    store.slots.update(
        {
            (medico.medico_id, _branch_start(WEDNESDAY, 15)),
            (medico.medico_id, _branch_start(WEDNESDAY, 16)),
        }
    )
    store.confirmed.add((medico.medico_id, WEEK_MONDAY))

    _at_wednesday_1230(store).set_current_week_hours(doctor, [_block(2, "15:00", "16:00")])

    assert store.slots == {(medico.medico_id, _branch_start(WEDNESDAY, 15))}
    assert (medico.medico_id, WEEK_MONDAY) not in store.confirmed


def test_the_administrator_plans_the_changed_week_from_the_new_hours() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    doctor = _doctor_user(store, medico)
    store.blocks[medico.medico_id] = [_block(2, "15:00", "17:00")]
    service = _at_wednesday_1230(store)
    service.set_current_week_hours(
        doctor, [_block(2, "15:00", "16:00"), _block(4, "12:00", "13:00")]
    )
    store.consultorios.add(CONSULTORIO)

    proposal = service.propose_week(_admin(), medico.medico_id, WEEK_MONDAY)

    starts = {item.inicio_utc for item in proposal}
    assert _branch_start(WEDNESDAY, 15) in starts
    assert _branch_start(WEDNESDAY, 16) not in starts
    assert _branch_start(date(2026, 11, 27), 12) in starts


# ---------- the administrator edits the proposal before creating it ----------


def test_only_the_selected_proposed_slots_are_created() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    store.blocks[medico.medico_id] = [_block(0, "12:00", "13:00"), _block(0, "15:00", "16:00")]

    created, _ = _service(store).generate_week(
        _admin(),
        medico.medico_id,
        CONSULTORIO,
        MONDAY,
        {_branch_start(MONDAY, 12), _branch_start(MONDAY, 15)},
    )

    assert created == 2
    assert {start for _doctor_id, start in store.slots} == {
        _branch_start(MONDAY, 12),
        _branch_start(MONDAY, 15),
    }


def test_a_selection_outside_the_proposal_is_refused() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    store.blocks[medico.medico_id] = [_block(0, "09:00", "10:00")]

    with pytest.raises(ValidationFailed):
        _service(store).generate_week(
            _admin(), medico.medico_id, CONSULTORIO, MONDAY, {_branch_start(MONDAY, 15)}
        )
    assert not store.confirmed


def test_an_empty_selection_creates_nothing_and_does_not_confirm_the_week() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    store.blocks[medico.medico_id] = [_block(0, "09:00", "10:00")]

    with pytest.raises(ValidationFailed):
        _service(store).generate_week(_admin(), medico.medico_id, CONSULTORIO, MONDAY, set())
    assert not store.confirmed


def test_the_proposal_tells_whether_the_week_was_already_generated() -> None:
    store = FakeHoursStore()
    medico = _doctor(store)
    store.blocks[medico.medico_id] = [_block(0, "08:00", "09:00")]
    service = _service(store)

    assert service.is_week_confirmed(_admin(), medico.medico_id, MONDAY) is False

    service.generate_week(_admin(), medico.medico_id, CONSULTORIO, MONDAY)

    assert service.is_week_confirmed(_admin(), medico.medico_id, MONDAY) is True


# ---------- sample collection belongs to the laboratory staff member of the week ----------


def test_the_laboratory_proposal_is_the_morning_of_each_weekday() -> None:
    store = FakeHoursStore()
    laboratorist = str(uuid.uuid4())
    store.laboratorists.add(laboratorist)

    proposal = _service(store).propose_laboratory_week(_admin(), laboratorist, MONDAY)

    # Monday to Saturday, 08:00 to 11:45 branch time: 6 days x 16 fifteen-minute steps.
    assert len(proposal) == 96
    assert {item.franja for item in proposal} == {"MANANA"}
    assert all(
        780 <= item.inicio_utc.astimezone(UTC).hour * 60 + item.inicio_utc.minute < 1035
        for item in proposal
    )


def test_only_a_laboratory_staff_member_can_be_in_charge_of_samples() -> None:
    store = FakeHoursStore()

    with pytest.raises(NotFound):
        _service(store).propose_laboratory_week(_admin(), str(uuid.uuid4()), MONDAY)


def test_the_laboratory_week_is_created_on_the_laboratory_agenda() -> None:
    store = FakeHoursStore()
    laboratorist = str(uuid.uuid4())
    store.laboratorists.add(laboratorist)
    store.consultorios.add(CONSULTORIO)

    created, _ = _service(store).generate_laboratory_week(
        _admin(), laboratorist, CONSULTORIO, MONDAY
    )

    assert created == 96
    assert {owner for owner, _start in store.slots} == {laboratorist}


def test_two_laboratory_staff_members_never_share_a_slot() -> None:
    store = FakeHoursStore()
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    store.laboratorists.update({first, second})
    store.consultorios.add(CONSULTORIO)
    service = _service(store)
    monday = {_branch_start(MONDAY, 8), _branch_start(MONDAY, 9)}
    service.generate_laboratory_week(_admin(), first, CONSULTORIO, MONDAY, monday)

    offered = {s.inicio_utc for s in service.propose_laboratory_week(_admin(), second, MONDAY)}

    assert not offered & monday
    assert len(offered) == 94
    with pytest.raises(ValidationFailed):
        service.generate_laboratory_week(_admin(), second, CONSULTORIO, MONDAY, monday)
    # The first one still sees their own hours.
    own = {s.inicio_utc for s in service.propose_laboratory_week(_admin(), first, MONDAY)}
    assert monday <= own
