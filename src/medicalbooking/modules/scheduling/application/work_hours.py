"""Doctor work hours and weekly slot generation.

The doctor declares the hours they work each week. The administrator looks at those hours, proposes
the one-hour appointment slots of a week, and creates them. Business rules live here, not in routes
or SQL.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from medicalbooking.modules.identity.application.ports import AccessProfile
from medicalbooking.modules.laboratory.application.ports import AuditEvent
from medicalbooking.modules.scheduling.application.ports import (
    Consultorio,
    DoctorProfile,
    ProposedSlot,
    SchedulingStore,
)
from medicalbooking.modules.scheduling.domain.clinic_hours import (
    BRANCH_TZ,
    MANANA,
    SLOT_MINUTES,
    TARDE,
    WorkBlock,
    franja_of_start,
    slot_starts,
    validate_work_blocks,
)
from medicalbooking.modules.scheduling.domain.policies import (
    PERM_DECLARE_HOURS,
    PERM_GENERATE_SLOTS,
)
from medicalbooking.shared.domain.errors import Conflict, Forbidden, NotFound, ValidationFailed

# How far ahead the administrator can create a week of slots.
MAX_WEEKS_AHEAD = 12
# Hours that start within this margin from now cannot change in the week in progress.
CURRENT_WEEK_LOCK = timedelta(hours=2)
# Stable codes the staff app shows as its own messages.
FUERA_DEL_MARGEN = "FUERA_DEL_MARGEN"
HORARIO_CON_CITAS = "HORARIO_CON_CITAS"
LABORATORIO_OCUPADO = "LABORATORIO_OCUPADO"


def next_monday(today: date) -> date:
    """The first Monday after `today`: where a change to the doctor's hours starts to apply."""
    return today + timedelta(days=7 - today.weekday())


@dataclass(frozen=True)
class DoctorHours:
    """The hours in force this week and the hours from next week on (the ones the doctor edits)."""

    actual: tuple[WorkBlock, ...]
    proximo: tuple[WorkBlock, ...]
    vigente_desde: date
    # Whether the administrator already generated the slots of next week.
    proximo_confirmado: bool
    # Hours starting before this instant cannot change in the week in progress.
    corte_semana_actual: datetime


def _week_starts(blocks: list[WorkBlock], semana: date) -> set[datetime]:
    """UTC start of every one-hour slot the blocks offer in the week that starts on `semana`."""
    starts: set[datetime] = set()
    for offset in range(7):
        day = semana + timedelta(days=offset)
        for block in blocks:
            if block.dia_semana == day.weekday():
                for start in slot_starts(block, SLOT_MINUTES):
                    starts.add(datetime.combine(day, start, BRANCH_TZ).astimezone(UTC))
    return starts


# Sample collection: 08:00 to 12:00, Monday to Saturday.
LABORATORY_BLOCKS = [
    WorkBlock(dia_semana=day, inicio=time(8, 0), fin=time(12, 0)) for day in range(6)
]


def _keep_selected(slots: list[ProposedSlot], selected: set[datetime] | None) -> list[ProposedSlot]:
    """The proposed slots the administrator kept; None keeps them all."""
    if selected is None:
        return slots
    proposed = {slot.inicio_utc for slot in slots}
    if not selected:
        raise ValidationFailed("Select at least one slot to create")
    if not selected <= proposed:
        raise ValidationFailed("The selected slots are not part of the proposal")
    return [slot for slot in slots if slot.inicio_utc in selected]


def _require(actor: AccessProfile, permission: str) -> None:
    if permission not in actor.permissions:
        raise Forbidden("Access to this resource is not allowed")


class WorkHoursService:
    def __init__(self, store: SchedulingStore, clock: Callable[[], datetime]) -> None:
        self._store = store
        self._clock = clock

    # ---------- the doctor ----------

    def get_my_work_hours(self, actor: AccessProfile) -> DoctorHours:
        _require(actor, PERM_DECLARE_HOURS)
        doctor = self._own_doctor(actor)
        return self._hours_of(doctor.medico_id)

    def set_my_work_hours(self, actor: AccessProfile, blocks: list[WorkBlock]) -> DoctorHours:
        """The doctor's weekly schedule from next week on. An empty list means no hours from then.

        Weeks already in progress or planned keep the hours they had: a change never reaches back.
        """
        _require(actor, PERM_DECLARE_HOURS)
        doctor = self._own_doctor(actor)
        validate_work_blocks(blocks)
        now = self._clock()
        effective = next_monday(now.astimezone(BRANCH_TZ).date())
        self._store.replace_work_blocks(doctor.medico_id, list(blocks), effective, now)
        self._audit(actor, "horario_trabajo", doctor.medico_id, "declarar_horario", now)
        return self._hours_of(doctor.medico_id)

    def set_current_week_hours(self, actor: AccessProfile, blocks: list[WorkBlock]) -> DoctorHours:
        """Change the hours of the week in progress. Slots inside the margin stay as they are.

        Free slots of removed hours are deleted; the week is un-confirmed so the administrator
        generates the slots of hours added to it.
        """
        _require(actor, PERM_DECLARE_HOURS)
        doctor = self._own_doctor(actor)
        validate_work_blocks(blocks)
        now = self._clock()
        today = now.astimezone(BRANCH_TZ).date()
        semana = today - timedelta(days=today.weekday())
        corte = now + CURRENT_WEEK_LOCK
        before = _week_starts(self._store.get_work_blocks(doctor.medico_id, today), semana)
        after = _week_starts(blocks, semana)
        if {s for s in before if s < corte} != {s for s in after if s < corte}:
            raise ValidationFailed(
                "Hours that start within two hours or have passed cannot change",
                code=FUERA_DEL_MARGEN,
            )
        removed = {s for s in before - after if s >= corte}
        if removed & self._store.slot_starts_with_history(doctor.medico_id, corte):
            raise Conflict(
                "There are appointments in the hours you are removing", code=HORARIO_CON_CITAS
            )
        next_monday = semana + timedelta(days=7)
        if not self._store.version_starts_on(doctor.medico_id, next_monday):
            # Next week keeps the hours it has; the change below applies from today on.
            kept = self._store.get_work_blocks(doctor.medico_id, next_monday)
            self._store.replace_work_blocks(doctor.medico_id, kept, next_monday, now)
        self._store.delete_slots(doctor.medico_id, sorted(removed))
        self._store.replace_work_blocks(doctor.medico_id, list(blocks), today, now)
        self._store.unconfirm_week(doctor.medico_id, semana)
        self._audit(actor, "horario_trabajo", doctor.medico_id, "declarar_horario_semana", now)
        return self._hours_of(doctor.medico_id)

    # ---------- the administrator ----------

    def doctor_work_hours(self, actor: AccessProfile, medico_id: str) -> DoctorHours:
        """What a doctor declared, for the administrator to plan from. Writes nothing."""
        _require(actor, PERM_GENERATE_SLOTS)
        doctor = self._active_doctor(medico_id)
        return self._hours_of(doctor.medico_id)

    def list_consultorios(self, actor: AccessProfile) -> list[Consultorio]:
        _require(actor, PERM_GENERATE_SLOTS)
        return self._store.list_consultorios()

    def propose_week(
        self, actor: AccessProfile, medico_id: str, semana: date
    ) -> list[ProposedSlot]:
        """The one-hour slots of the week that starts on `semana`. Writes nothing."""
        _require(actor, PERM_GENERATE_SLOTS)
        doctor, blocks = self._week_inputs(medico_id, semana)
        return self._slots(blocks, semana, window=TARDE)

    def is_week_confirmed(self, actor: AccessProfile, medico_id: str, semana: date) -> bool:
        """Whether the administrator already generated the slots of that week. Writes nothing."""
        _require(actor, PERM_GENERATE_SLOTS)
        doctor = self._active_doctor(medico_id)
        return self._store.week_confirmed(doctor.medico_id, semana)

    def generate_week(
        self,
        actor: AccessProfile,
        medico_id: str,
        consultorio_id: str,
        semana: date,
        selected: set[datetime] | None = None,
    ) -> tuple[int, int]:
        """Create the week's slots in one consultorio. Returns (created, already there).

        `selected` keeps only the proposed slots with those UTC starts; None creates them all.
        """
        _require(actor, PERM_GENERATE_SLOTS)
        doctor, blocks = self._week_inputs(medico_id, semana)
        if not self._store.consultorio_is_active(consultorio_id):
            raise NotFound("Consultorio not found")
        slots = _keep_selected(self._slots(blocks, semana, window=TARDE), selected)
        created, existing = self._store.insert_generated_slots(
            doctor.medico_id,
            consultorio_id,
            semana,
            semana + timedelta(days=6),
            [(slot.inicio_utc, slot.fin_utc) for slot in slots],
        )
        now = self._clock()
        self._store.confirm_week(doctor.medico_id, semana, now)
        self._audit(actor, "horario", doctor.medico_id, "generar_horarios", now)
        return created, existing

    # ---------- the laboratory staff member in charge of the week ----------

    def list_laboratorists(self, actor: AccessProfile) -> list[tuple[str, str]]:
        _require(actor, PERM_GENERATE_SLOTS)
        return self._store.list_laboratorists()

    def propose_laboratory_week(
        self, actor: AccessProfile, laboratorista_id: str, semana: date
    ) -> list[ProposedSlot]:
        """Sample slots (08:00 to 12:00, Monday to Saturday) of the week. Writes nothing."""
        _require(actor, PERM_GENERATE_SLOTS)
        self._validate_week(semana)
        laboratorist = self._active_laboratorist(laboratorista_id)
        return self._free_laboratory_slots(laboratorist, semana)

    def generate_laboratory_week(
        self,
        actor: AccessProfile,
        laboratorista_id: str,
        consultorio_id: str,
        semana: date,
        selected: set[datetime] | None = None,
    ) -> tuple[int, int]:
        """Create the week's sample slots in one consultorio, for the laboratory staff member."""
        _require(actor, PERM_GENERATE_SLOTS)
        self._validate_week(semana)
        laboratorist = self._active_laboratorist(laboratorista_id)
        if not self._store.consultorio_is_active(consultorio_id):
            raise NotFound("Consultorio not found")
        slots = _keep_selected(self._free_laboratory_slots(laboratorist, semana), selected)
        outcome = self._store.insert_laboratory_slots(
            laboratorist,
            consultorio_id,
            semana,
            semana + timedelta(days=6),
            [(slot.inicio_utc, slot.fin_utc) for slot in slots],
        )
        if outcome is None:
            raise Conflict(
                "Another laboratory staff member already holds some of these slots",
                code=LABORATORIO_OCUPADO,
            )
        self._audit(actor, "horario", laboratorist, "generar_horarios_laboratorio", self._clock())
        return outcome

    # ---------- helpers ----------

    def _free_laboratory_slots(self, laboratorista_id: str, semana: date) -> list[ProposedSlot]:
        """The week's sample slots no other laboratory staff member holds: one person per 15-minute slot."""
        slots = self._slots(LABORATORY_BLOCKS, semana, window=MANANA)
        taken = self._store.laboratory_starts_taken(
            laboratorista_id, [slot.inicio_utc for slot in slots]
        )
        return [slot for slot in slots if slot.inicio_utc not in taken]

    def _active_laboratorist(self, usuario_id: str) -> str:
        if not self._store.laboratorist_exists(usuario_id):
            raise NotFound("Laboratory staff member not found")
        return usuario_id

    def _own_doctor(self, actor: AccessProfile) -> DoctorProfile:
        doctor = self._store.doctor_profile_for_user(actor.user_id)
        if doctor is None or not doctor.activo:
            raise Forbidden("Access to this resource is not allowed")
        return doctor

    def _active_doctor(self, medico_id: str) -> DoctorProfile:
        doctor = self._store.doctor_profile_by_id(str(medico_id))
        if doctor is None or not doctor.activo:
            raise NotFound("Doctor not found")
        return doctor

    def _week_inputs(self, medico_id: str, semana: date) -> tuple[DoctorProfile, list[WorkBlock]]:
        self._validate_week(semana)
        doctor = self._active_doctor(medico_id)
        if not self._store.declared_hours_exist(doctor.medico_id):
            raise Conflict("The doctor has not declared work hours")
        today = self._clock().astimezone(BRANCH_TZ).date()
        # The hours in force from that Monday on, or from today for the week in progress.
        return doctor, self._store.get_work_blocks(doctor.medico_id, max(semana, today))

    def _hours_of(self, medico_id: str) -> DoctorHours:
        today = self._clock().astimezone(BRANCH_TZ).date()
        semana = next_monday(today)
        return DoctorHours(
            actual=tuple(self._store.get_work_blocks(medico_id, today)),
            proximo=tuple(self._store.get_work_blocks(medico_id, semana)),
            vigente_desde=semana,
            proximo_confirmado=self._store.week_confirmed(medico_id, semana),
            corte_semana_actual=self._clock() + CURRENT_WEEK_LOCK,
        )

    def _validate_week(self, semana: date) -> None:
        if semana.weekday() != 0:
            raise ValidationFailed("'semana' must be a Monday")
        today = self._clock().astimezone(BRANCH_TZ).date()
        if semana + timedelta(days=6) < today:
            raise ValidationFailed("That week has already passed")
        if semana > today + timedelta(weeks=MAX_WEEKS_AHEAD):
            raise ValidationFailed(f"Weeks can be created at most {MAX_WEEKS_AHEAD} weeks ahead")

    def _slots(
        self, blocks: list[WorkBlock], semana: date, window: str | None = None
    ) -> list[ProposedSlot]:
        """One-hour slots of the seven days from `semana`, skipping the ones already started.

        `window` keeps only the slots of one window; None keeps every window.
        """
        now = self._clock()
        proposed: list[ProposedSlot] = []
        for offset in range(7):
            day = semana + timedelta(days=offset)
            for block in sorted(blocks, key=lambda b: b.inicio):
                if block.dia_semana != day.weekday():
                    continue
                for start in slot_starts(block, SLOT_MINUTES):
                    begins = datetime.combine(day, start, BRANCH_TZ).astimezone(UTC)
                    if begins <= now:
                        continue
                    ends = begins + timedelta(minutes=SLOT_MINUTES)
                    franja = franja_of_start(start)
                    assert franja is not None  # slot_starts only yields slots inside a window
                    if window is not None and franja != window:
                        continue
                    proposed.append(ProposedSlot(inicio_utc=begins, fin_utc=ends, franja=franja))
        return proposed

    def _audit(
        self, actor: AccessProfile, entidad: str, entidad_id: str, accion: str, when: datetime
    ) -> None:
        self._store.record_audit(
            AuditEvent(
                actor_user_id=actor.user_id,
                paciente_id=None,
                entidad=entidad,
                entidad_id=entidad_id,
                accion=accion,
                resultado="OK",
                occurred_at=when,
            )
        )
