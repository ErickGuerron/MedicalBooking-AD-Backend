"""Ports for scheduling. The SQL adapter implements them; use cases never import SQL."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Protocol

from medicalbooking.modules.laboratory.application.ports import AuditEvent
from medicalbooking.modules.scheduling.domain.clinic_hours import WorkBlock


@dataclass(frozen=True)
class AvailableSlot:
    horario_id: str
    medico_id: str
    inicio_utc: datetime
    fin_utc: datetime
    # Public name of the doctor; None when the adapter does not know it.
    medico_nombre: str | None = None
    # Where the slot is attended: the agenda's consultorio and its sede. None when unknown.
    consultorio_id: str | None = None
    consultorio_nombre: str | None = None
    sede_id: str | None = None
    sede_nombre: str | None = None


@dataclass(frozen=True)
class Appointment:
    id: str
    key: str
    patient_user_id: str
    horario_id: str
    servicio_id: str
    estado: str
    motivo: str | None
    expiracion_reserva: datetime | None


@dataclass(frozen=True)
class AppointmentSummary:
    """Listing row. The patient is set on doctor agenda and admin listing,
    never on a patient's."""

    id: str
    estado: str
    inicio_utc: datetime
    fin_utc: datetime
    paciente_id: str | None = None
    paciente_nombre: str | None = None
    medico_id: str | None = None
    medico_nombre: str | None = None
    medico_registro: str | None = None
    medico_telefono: str | None = None
    tiene_aprobacion: bool = False
    # Where the appointment is attended. None on listings that do not select it.
    consultorio_id: str | None = None
    consultorio_nombre: str | None = None
    sede_id: str | None = None
    sede_nombre: str | None = None
    # The patient's own listing: the confirmed payment to refund,
    # and the state of the newest refund.
    pago_id: str | None = None
    reembolso_estado: str | None = None


@dataclass(frozen=True)
class ReserveCommand:
    key: str
    patient_user_id: str
    horario_id: str
    servicio_id: str
    motivo: str | None
    now: datetime
    hold_until: datetime


class ReserveStatus(Enum):
    CREATED = "created"
    SLOT_UNAVAILABLE = "slot_unavailable"
    NO_PATIENT_PROFILE = "no_patient_profile"


@dataclass(frozen=True)
class ReserveOutcome:
    status: ReserveStatus
    appointment: Appointment | None


@dataclass(frozen=True)
class CancelCommand:
    actor_user_id: str
    appointment_id: str
    now: datetime
    # True: the actor cancels as the doctor of the appointment's agenda. False: as its patient.
    as_medico: bool = False
    # Only set for a doctor's cancellation; a patient's cancellation carries None.
    motivo_codigo: str | None = None
    motivo_texto: str | None = None


class CancelStatus(Enum):
    CANCELLED = "cancelled"
    NOT_FOUND_OR_FORBIDDEN = "not_found_or_forbidden"
    NOT_CANCELLABLE = "not_cancellable"
    WINDOW_CLOSED = "window_closed"
    REQUIRES_APPROVAL = "requires_approval"


@dataclass(frozen=True)
class CancelOutcome:
    status: CancelStatus
    appointment: Appointment | None
    # Only for REQUIRES_APPROVAL: the stable codes that blocked the doctor's cancellation.
    blockers: tuple[str, ...] = ()


@dataclass(frozen=True)
class CloseConsultationCommand:
    actor_user_id: str
    appointment_id: str
    now: datetime
    allowed_states: frozenset[str]
    observaciones: str | None
    plan_tratamiento: str | None


@dataclass(frozen=True)
class OpenConsultationCommand:
    actor_user_id: str
    appointment_id: str
    now: datetime
    allowed_states: frozenset[str]


class ConsultationStatus(Enum):
    CREATED = "created"
    EXISTING = "existing"
    NOT_FOUND_OR_FORBIDDEN = "not_found_or_forbidden"
    STATE_NOT_ALLOWED = "state_not_allowed"
    CLOSED = "closed"
    ALREADY_CLOSED = "already_closed"


@dataclass(frozen=True)
class Consultation:
    id: str
    cita_id: str
    estado: str
    inicio_atencion: datetime | None
    motivo_consulta: str | None
    observaciones: str | None = None
    plan_tratamiento: str | None = None
    fin_atencion: datetime | None = None


@dataclass(frozen=True)
class ConsultationOutcome:
    status: ConsultationStatus
    consultation: Consultation | None


@dataclass(frozen=True)
class MarkNoShowCommand:
    actor_user_id: str
    appointment_id: str
    now: datetime
    allowed_states: frozenset[str]


@dataclass(frozen=True)
class MarkSampleCommand:
    """The laboratory staff member in charge of the day records one sample collection."""

    actor_user_id: str
    appointment_id: str
    now: datetime
    asistio: bool


class SampleStatus(Enum):
    MARKED = "marked"
    NOT_FOUND_OR_FORBIDDEN = "not_found_or_forbidden"
    STATE_NOT_ALLOWED = "state_not_allowed"
    NOT_STARTED = "not_started"
    NOT_TODAY = "not_today"


class NoShowStatus(Enum):
    MARKED = "marked"
    NOT_FOUND_OR_FORBIDDEN = "not_found_or_forbidden"
    STATE_NOT_ALLOWED = "state_not_allowed"
    NOT_STARTED = "not_started"


class ApprovalStatus(Enum):
    APPROVED = "approved"
    NOT_FOUND = "not_found"
    NOT_CANCELLABLE = "not_cancellable"
    WINDOW_CLOSED = "window_closed"
    ALREADY_APPROVED = "already_approved"


@dataclass(frozen=True)
class Consultorio:
    id: str
    nombre: str
    sede: str


@dataclass(frozen=True)
class ConsultorioDetail:
    id: str
    nombre: str
    activo: bool


@dataclass(frozen=True)
class SedeDetail:
    id: str
    nombre: str
    direccion: str | None
    activo: bool
    consultorios: tuple[ConsultorioDetail, ...]
    # Optional map position. Both are set or both are None; a sede without them is not placed.
    latitud: float | None = None
    longitud: float | None = None


@dataclass(frozen=True)
class ConsultorioOwned:
    """A consultorio with the sede it belongs to: what the admin edits and checks."""

    id: str
    sede_id: str
    nombre: str
    activo: bool


@dataclass(frozen=True)
class DoctorProfile:
    medico_id: str
    duracion_cita_min: int
    activo: bool


@dataclass(frozen=True)
class ProposedSlot:
    inicio_utc: datetime
    fin_utc: datetime
    franja: str


class OfficeStore(Protocol):
    """Sedes and consultorios as an administrator manages them. Writes return False (not raise)
    only for a duplicate consultorio name in the same sede; the service turns that into a 409."""

    def list_sedes(self) -> list[SedeDetail]: ...

    def get_sede(self, sede_id: str) -> SedeDetail | None: ...

    def insert_sede(
        self,
        sede_id: str,
        nombre: str,
        direccion: str | None,
        latitud: float | None,
        longitud: float | None,
    ) -> None: ...

    def update_sede(
        self,
        sede_id: str,
        nombre: str,
        direccion: str | None,
        activo: bool,
        latitud: float | None,
        longitud: float | None,
    ) -> None: ...

    def get_consultorio(self, consultorio_id: str) -> ConsultorioOwned | None: ...

    def insert_consultorio(self, consultorio_id: str, sede_id: str, nombre: str) -> bool: ...

    def update_consultorio(self, consultorio_id: str, nombre: str, activo: bool) -> bool: ...

    def has_future_bookings(self, consultorio_ids: list[str], now: datetime) -> bool:
        """True when an active booking holds a slot in these consultorios starting after `now`."""
        ...


class SchedulingStore(Protocol):
    def doctor_profile_for_user(self, user_id: str) -> DoctorProfile | None: ...

    def doctor_profile_by_id(self, medico_id: str) -> DoctorProfile | None: ...

    def get_work_blocks(self, medico_id: str, on: date) -> list[WorkBlock]:
        """The hours in force on `on`: the latest version effective on or before that day."""
        ...

    def declared_hours_exist(self, medico_id: str) -> bool: ...

    def list_consultorios(self) -> list[Consultorio]: ...

    def replace_work_blocks(
        self, medico_id: str, blocks: list[WorkBlock], effective_from: date, now: datetime
    ) -> None:
        """Set the hours from `effective_from` on. A later change for the same day replaces it,
        and un-confirms that week."""
        ...

    def week_confirmed(self, medico_id: str, semana: date) -> bool:
        """Whether the administrator generated the slots of that week."""
        ...

    def confirm_week(self, medico_id: str, semana: date, now: datetime) -> None: ...

    def unconfirm_week(self, medico_id: str, semana: date, now: datetime) -> None: ...

    def version_starts_on(self, medico_id: str, day: date) -> bool:
        """Whether hours were declared with effect from exactly that day."""
        ...

    def slot_starts_with_history(self, medico_id: str, since: datetime) -> set[datetime]:
        """UTC starts from `since` on that have an appointment record, in any state."""
        ...

    def delete_slots(self, medico_id: str, starts: list[datetime]) -> None:
        """Remove the doctor's slots at these UTC starts, only those with no appointment record."""
        ...

    def consultorio_is_active(self, consultorio_id: str) -> bool: ...

    def insert_generated_slots(
        self,
        medico_id: str,
        consultorio_id: str,
        desde: date,
        hasta: date,
        slots: list[tuple[datetime, datetime]],
    ) -> tuple[int, int]:
        """Create the slots that do not exist yet: (created, already there)."""
        ...

    def insert_laboratory_slots(
        self,
        laboratorista_id: str,
        consultorio_id: str,
        desde: date,
        hasta: date,
        slots: list[tuple[datetime, datetime]],
    ) -> tuple[int, int] | None:
        """Like insert_generated_slots, for the laboratory staff member in charge of the week.

        None, writing nothing, when another one already holds any of these starts."""
        ...

    def laboratory_starts_taken(
        self, laboratorista_id: str, starts: list[datetime]
    ) -> set[datetime]:
        """Which of these UTC starts another laboratory staff member already holds."""
        ...

    def laboratorist_exists(self, usuario_id: str) -> bool:
        """Whether the user holds the LABORATORISTA role."""
        ...

    def list_laboratorists(self) -> list[tuple[str, str]]:
        """Active laboratory staff members as (usuario id, full name)."""
        ...

    def service_franja(self, servicio_id: str) -> str | None: ...

    def service_duration(self, servicio_id: str) -> int | None: ...

    def list_available(
        self,
        start: datetime,
        end: datetime,
        medico_id: str | None,
        limit: int,
        especialidad_id: int | None = None,
        franja: str | None = None,
        now: datetime | None = None,
        duracion_min: int | None = None,
        sede_id: str | None = None,
    ) -> list[AvailableSlot]:
        """Free slots in the window. With `now`, a slot whose pending hold ended by `now` also
        counts as free; booking it releases that hold first. With `sede_id`, only the slots whose
        agenda's consultorio belongs to that sede."""
        ...

    def find_slot(self, horario_id: str) -> datetime | None:
        """Return the slot start (timezone-aware UTC), or None when it does not exist."""
        ...

    def service_is_active(self, servicio_id: str) -> bool: ...

    def find_appointment_by_key(self, key: str) -> Appointment | None: ...

    def late_cancellations_since(
        self, patient_user_id: str, *, since: datetime, notice_hours: int
    ) -> int:
        """Count the patient's cancellations made at or after since, less than notice_hours
        before the slot start (a cancellation after the start counts too)."""
        ...

    def has_doctor_profile(self, user_id: str) -> bool: ...

    def list_patient_appointments(
        self, patient_user_id: str, estado: str | None, limit: int, offset: int
    ) -> list[AppointmentSummary]:
        """One page of the patient's own appointments, ordered by slot start then id."""
        ...

    def list_laboratory_appointments(
        self, user_id: str, estado: str | None, limit: int, offset: int
    ) -> list[AppointmentSummary]:
        """The sample collections of the laboratory staff member's own agenda."""
        ...

    def list_agenda_appointments(
        self, doctor_user_id: str, estado: str | None, limit: int, offset: int
    ) -> list[AppointmentSummary]:
        """One page of appointments booked on the doctor's own agendas."""
        ...

    def list_cancellation_candidates(
        self,
        estado: str | None,
        limit: int,
        offset: int,
        medico_registro: str | None = None,
    ) -> list[AppointmentSummary]:
        """One page of appointments for cancellation review. Doctor identity only: no patient
        and no doctor phone are returned."""
        ...

    def record_audit(self, event: AuditEvent) -> None: ...

    def reserve(self, command: ReserveCommand) -> ReserveOutcome: ...

    def open_consultation(self, command: OpenConsultationCommand) -> ConsultationOutcome:
        """Open (once) the consultation of an appointment of the actor's own agenda."""
        ...

    def mark_no_show(self, command: MarkNoShowCommand) -> NoShowStatus:
        """Set NO_ASISTIO on an appointment of the doctor's agenda, once its slot has started."""
        ...

    def mark_sample_outcome(self, command: MarkSampleCommand) -> SampleStatus:
        """Attended (COMPLETADA) or not (NO_ASISTIO) for a sample of the laboratory's own day."""
        ...

    def close_consultation(self, command: CloseConsultationCommand) -> ConsultationOutcome:
        """Record the attention notes and close the consultation (CERRADA), once."""
        ...

    def cancel(self, command: CancelCommand) -> CancelOutcome: ...

    def approve_doctor_cancellation(
        self, appointment_id: str, approver_user_id: str, motivo: str, now: datetime
    ) -> ApprovalStatus: ...

    def expire_overdue_holds(self, now: datetime, limit: int) -> int:
        """Expire up to ``limit`` pending holds whose hold ended by ``now``; return how many."""
        ...
