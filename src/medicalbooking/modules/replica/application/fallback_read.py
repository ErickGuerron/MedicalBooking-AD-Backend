"""Patient results served from the read replicas during a SQL Server outage (spec 8.3, S8).

Order of a fallback read, and why:
1. The patient is resolved from the account: the account must be ACTIVO and hold the
   own-results permission. Nothing about the patient is read before this check.
2. The audit record is written. If it cannot be written, the read is rejected (fail closed).
3. Only then the results are read from the replica, which checks the same rule again.

A denied request is never audited as authorized. Only identifiers and the outcome are
audited, never clinical values.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

import psycopg

from medicalbooking.modules.scheduling.domain.clinic_hours import BRANCH_TZ

logger = logging.getLogger(__name__)


class AccountNotActive(Exception):
    """The account is missing, blocked or not active in the replica. Nothing is served."""


class AccessDenied(Exception):
    """The account lacks the own-results permission, or no patient belongs to it."""


class AuditUnavailable(Exception):
    """The audit store could not record the read; the read must not be served."""


@dataclass(frozen=True)
class AuditRecord:
    fecha_evento: datetime
    paciente_id: str | None
    actor_id: str
    accion: str
    entidad: str
    resultado: str
    correlation_id: str
    ip_origen: str | None

    def as_document(self) -> dict[str, object]:
        return {
            "fecha_evento": self.fecha_evento,
            "paciente_id": self.paciente_id,
            "actor_id": self.actor_id,
            "accion": self.accion,
            "entidad": self.entidad,
            "resultado": self.resultado,
            "correlation_id": self.correlation_id,
            "ip_origen": self.ip_origen,
        }


@dataclass(frozen=True)
class PatientResults:
    patient_id: UUID
    orders: tuple[object, ...]


@dataclass(frozen=True)
class SchedulesRead:
    """The doctors' schedules and the source they were read from: "replica" or "mongo"."""

    fuente: str
    medicos: list[dict]


class AuditSink(Protocol):
    def append(self, record: AuditRecord) -> None: ...


class PatientResolver(Protocol):
    def patient_for(self, usuario_id: UUID) -> UUID: ...


class ReplicaReader(Protocol):
    def results_of(self, patient_id: UUID, usuario_id: UUID) -> PatientResults: ...

    def assert_active(self, usuario_id: UUID) -> None: ...

    def doctor_schedules(self, on: date) -> list[dict]: ...

    def services(self) -> list[tuple]: ...

    def specialties(self) -> list[tuple]: ...

    def doctors(self) -> list[tuple]: ...

    def appointments_of(
        self, patient_id: UUID, usuario_id: UUID, estado: str | None, limit: int, offset: int
    ) -> list[tuple]: ...

    def own_account(self, usuario_id: UUID) -> dict: ...

    def latest_payment_of_invoice(self, usuario_id: UUID, factura_id: UUID) -> tuple | None: ...

    def latest_refund_of_payment(
        self, usuario_id: UUID, pago_id: UUID
    ) -> tuple[bool, str | None]: ...


class FallbackSchedulesReader(Protocol):
    """The second source of the schedules: the same information from MongoDB Atlas."""

    def doctor_schedules(self, on: date) -> list[dict]: ...


class FallbackReadService:
    def __init__(
        self,
        sink: AuditSink,
        reader: ReplicaReader,
        resolver: PatientResolver,
        clock: Callable[[], datetime],
        fallback_schedules: FallbackSchedulesReader | None = None,
    ) -> None:
        self._sink = sink
        self._reader = reader
        self._resolver = resolver
        self._clock = clock
        self._fallback_schedules = fallback_schedules

    def results_for(self, actor_id: UUID, correlation_id: UUID, ip: str | None) -> PatientResults:
        try:
            patient_id = self._resolver.patient_for(actor_id)
        except (AccessDenied, AccountNotActive):
            self._audit_denial(actor_id, correlation_id, ip)
            raise
        self._sink.append(
            AuditRecord(
                fecha_evento=self._clock(),
                paciente_id=str(patient_id),
                actor_id=str(actor_id),
                accion="READ_CONTINGENCY",
                entidad="resultados_laboratorio",
                resultado="AUTORIZADA",
                correlation_id=str(correlation_id),
                ip_origen=ip,
            )
        )
        return self._reader.results_of(patient_id, actor_id)

    # ---------- read-only screens: the regular GETs served from the replica ----------

    def assert_active(self, actor_id: UUID) -> None:
        """The account must be ACTIVO in the replica (catalog reads need no other permission)."""
        self._reader.assert_active(actor_id)

    def services(self) -> list[tuple]:
        """Catalog text only, no patient data: not audited."""
        return self._reader.services()

    def specialties(self) -> list[tuple]:
        return self._reader.specialties()

    def doctors(self) -> list[tuple]:
        return self._reader.doctors()

    def appointments_for(
        self,
        actor_id: UUID,
        correlation_id: UUID,
        ip: str | None,
        *,
        estado: str | None,
        limit: int,
        offset: int,
    ) -> list[tuple]:
        """The patient's own appointments, in the same order as the results read: the account is
        resolved, the read is audited (a failed audit refuses it), and only then it is served."""
        try:
            patient_id = self._resolver.patient_for(actor_id)
        except (AccessDenied, AccountNotActive):
            self._audit_denial(actor_id, correlation_id, ip, entidad="citas")
            raise
        self._sink.append(
            AuditRecord(
                fecha_evento=self._clock(),
                paciente_id=str(patient_id),
                actor_id=str(actor_id),
                accion="READ_CONTINGENCY",
                entidad="citas",
                resultado="AUTORIZADA",
                correlation_id=str(correlation_id),
                ip_origen=ip,
            )
        )
        return self._reader.appointments_of(patient_id, actor_id, estado, limit, offset)

    def own_account(self, actor_id: UUID) -> dict:
        """The caller's roles, permissions and (for a patient) name, for GET /me."""
        return self._reader.own_account(actor_id)

    def checkout_status_for(
        self, actor_id: UUID, correlation_id: UUID, ip: str | None, factura_id: UUID
    ) -> tuple | None:
        """Newest payment of an own invoice. Audited before the read; a failed audit refuses it."""
        self._audit_billing(actor_id, correlation_id, ip)
        return self._reader.latest_payment_of_invoice(actor_id, factura_id)

    def refund_status_for(
        self, actor_id: UUID, correlation_id: UUID, ip: str | None, pago_id: UUID
    ) -> tuple[bool, str | None]:
        """Newest refund of an own payment. Audited before the read; a failed audit refuses it."""
        self._audit_billing(actor_id, correlation_id, ip)
        return self._reader.latest_refund_of_payment(actor_id, pago_id)

    def _audit_billing(self, actor_id: UUID, correlation_id: UUID, ip: str | None) -> None:
        try:
            self._reader.assert_active(actor_id)
        except AccountNotActive:
            self._audit_denial(actor_id, correlation_id, ip, entidad="pagos")
            raise
        self._sink.append(
            AuditRecord(
                fecha_evento=self._clock(),
                paciente_id=None,
                actor_id=str(actor_id),
                accion="READ_CONTINGENCY",
                entidad="pagos",
                resultado="AUTORIZADA",
                correlation_id=str(correlation_id),
                ip_origen=ip,
            )
        )

    def schedules_for(self, actor_id: UUID, correlation_id: UUID, ip: str | None) -> list[dict]:
        return self.schedules_read(actor_id, correlation_id, ip).medicos

    def schedules_read(self, actor_id: UUID, correlation_id: UUID, ip: str | None) -> SchedulesRead:
        """Doctors' work hours in force today. Staff schedules only: no patient data.

        Same order as the results read: the account is checked, the read is audited (a failed
        audit refuses it), and only then the schedules are read. The Supabase replica is tried
        first; only a connection failure there falls back to the MongoDB snapshot, which holds
        the same information. Any other error propagates unchanged.

        If the account check itself cannot reach Supabase and the MongoDB fallback is configured,
        the account check is skipped for this read and the audit says so
        (AUTORIZADA_SIN_VERIFICAR_CUENTA). The audit is still written first and fails closed.
        """
        account_verified = True
        try:
            self._reader.assert_active(actor_id)
        except AccountNotActive:
            self._audit_denial(actor_id, correlation_id, ip, entidad="horario_trabajo")
            raise
        except psycopg.OperationalError:
            # The account check cannot reach Supabase. The JWT signature was already verified and
            # the schedules are staff data, so the MongoDB fallback serves them, audited as
            # unverified. Without the fallback the outage is reported as before.
            if self._fallback_schedules is None:
                raise
            account_verified = False
        on = self._clock().astimezone(BRANCH_TZ).date()
        self._sink.append(
            AuditRecord(
                fecha_evento=self._clock(),
                paciente_id=None,
                actor_id=str(actor_id),
                accion="READ_CONTINGENCY",
                entidad="horario_trabajo",
                resultado="AUTORIZADA" if account_verified else "AUTORIZADA_SIN_VERIFICAR_CUENTA",
                correlation_id=str(correlation_id),
                ip_origen=ip,
            )
        )
        fallback = self._fallback_schedules
        try:
            medicos = self._reader.doctor_schedules(on)
        except psycopg.OperationalError:
            if fallback is None:
                raise
        else:
            return SchedulesRead(fuente="replica", medicos=medicos)
        # Outside the except block: the Supabase error is not chained into a MongoDB failure.
        return SchedulesRead(fuente="mongo", medicos=fallback.doctor_schedules(on))

    def _audit_denial(
        self,
        actor_id: UUID,
        correlation_id: UUID,
        ip: str | None,
        entidad: str = "resultados_laboratorio",
    ) -> None:
        """Record a refused attempt without patient data. A failed audit keeps the refusal."""
        try:
            self._sink.append(
                AuditRecord(
                    fecha_evento=self._clock(),
                    paciente_id=None,
                    actor_id=str(actor_id),
                    accion="READ_CONTINGENCY",
                    entidad=entidad,
                    resultado="DENEGADA",
                    correlation_id=str(correlation_id),
                    ip_origen=ip,
                )
            )
        except AuditUnavailable as error:
            # The refusal stands. Log the error type only: the gap must be visible.
            logger.error("denial not audited: %s", type(error).__name__)
