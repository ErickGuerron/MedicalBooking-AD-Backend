"""Patient results served from the read replicas during a SQL Server outage (spec 8.3, S8).

Order of a fallback read, and why:
1. The patient is resolved from the account: the account must be ACTIVO and hold the
   own-results permission. Nothing about the patient is read before this check.
2. The audit record is written. If it cannot be written, the read is rejected (fail closed).
3. Only then the results are read from the replica, which checks the same rule again.

A denied request is never audited as authorized. Only identifiers and the outcome are
audited, never clinical values.

Second source. When the Supabase replica itself cannot be reached (a connection failure, never
any other error) and the MongoDB reader is configured, the read-only screens are served from the
MongoDB Atlas snapshot and say so (fuente "mongo"). Once a request has found Supabase unreachable,
its remaining reads go straight to MongoDB instead of waiting for a second connection timeout.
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


REPLICA_SOURCE = "replica"
MONGO_SOURCE = "mongo"

# Audit outcomes beyond AUTORIZADA / DENEGADA: how far the account could be verified.
UNVERIFIED = "AUTORIZADA_SIN_VERIFICAR_CUENTA"
VERIFIED_IN_MONGO = "AUTORIZADA_VERIFICADA_EN_MONGO"

CATALOGS = ("servicios", "especialidades", "medicos")


@dataclass(frozen=True)
class SourcedRows:
    """Rows of a read-only screen and the source they were read from: "replica" or "mongo"."""

    fuente: str
    rows: list[tuple]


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


class FallbackScreensReader(Protocol):
    """The second source of the read-only screens: the MongoDB Atlas snapshot.

    ``account_active`` answers True (ACTIVO), False (another state, or deleted) or None (the
    snapshot holds nothing about the account). ``patient_for`` raises AccountNotActive or
    AccessDenied unless the snapshot holds the account as ACTIVO with exactly one patient.
    """

    def account_active(self, usuario_id: UUID) -> bool | None: ...

    def patient_for(self, usuario_id: UUID) -> UUID: ...

    def services(self) -> list[tuple]: ...

    def specialties(self) -> list[tuple]: ...

    def doctors(self) -> list[tuple]: ...

    def appointments_of(
        self, patient_id: UUID, estado: str | None, limit: int, offset: int
    ) -> list[tuple]: ...


class FallbackReadService:
    def __init__(
        self,
        sink: AuditSink,
        reader: ReplicaReader,
        resolver: PatientResolver,
        clock: Callable[[], datetime],
        fallback_schedules: FallbackSchedulesReader | None = None,
        fallback_screens: FallbackScreensReader | None = None,
    ) -> None:
        self._sink = sink
        self._reader = reader
        self._resolver = resolver
        self._clock = clock
        self._fallback_schedules = fallback_schedules
        self._fallback_screens = fallback_screens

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

    def catalog_read(
        self,
        catalog: str,
        actor_id: UUID | None,
        correlation_id: UUID,
        ip: str | None,
    ) -> SourcedRows:
        """One catalog ("servicios", "especialidades", "medicos"): catalog text and staff names,
        no patient data. ``actor_id`` None is the public services list, which needs no session.

        A verified read is not audited, like the catalog in SQL Server. With an actor, the
        account must be ACTIVO in the replica (AccountNotActive otherwise). When Supabase cannot
        be reached, the account is checked in the MongoDB snapshot instead: ACTIVO there serves
        the read; another state or a deleted account is refused like in the replica. When the
        snapshot holds nothing about the account, the schedules rule applies (the JWT signature
        was verified and the data is not personal): the read is served, audited first as
        AUTORIZADA_SIN_VERIFICAR_CUENTA, and refused if that audit cannot be written.
        """
        if catalog not in CATALOGS:
            raise ValueError(f"unknown catalog {catalog!r}")
        mongo: FallbackScreensReader | None = None
        if actor_id is not None:
            mongo = self._catalog_access(actor_id, correlation_id, ip, catalog)
        if mongo is None:
            try:
                return SourcedRows(REPLICA_SOURCE, _catalog_rows(self._reader, catalog))
            except psycopg.OperationalError:
                if self._fallback_screens is None:
                    raise
                mongo = self._fallback_screens
        # Outside the except block: the Supabase error is not chained into a MongoDB failure.
        return SourcedRows(MONGO_SOURCE, _catalog_rows(mongo, catalog))

    def _catalog_access(
        self, actor_id: UUID, correlation_id: UUID, ip: str | None, catalog: str
    ) -> FallbackScreensReader | None:
        """Check the account for a catalog read. None: verified in the replica. Otherwise the
        MongoDB reader that must serve the read, because Supabase could not be reached."""
        try:
            self._reader.assert_active(actor_id)
            return None
        except psycopg.OperationalError:
            if self._fallback_screens is None:
                raise
            mongo = self._fallback_screens
        verdict = mongo.account_active(actor_id)
        if verdict is False:
            raise AccountNotActive("account not active in the MongoDB snapshot")
        if verdict is None:
            self._sink.append(
                AuditRecord(
                    fecha_evento=self._clock(),
                    paciente_id=None,
                    actor_id=str(actor_id),
                    accion="READ_CONTINGENCY",
                    entidad=catalog,
                    resultado=UNVERIFIED,
                    correlation_id=str(correlation_id),
                    ip_origen=ip,
                )
            )
        return mongo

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
        return self.appointments_read(
            actor_id, correlation_id, ip, estado=estado, limit=limit, offset=offset
        ).rows

    def appointments_read(
        self,
        actor_id: UUID,
        correlation_id: UUID,
        ip: str | None,
        *,
        estado: str | None,
        limit: int,
        offset: int,
    ) -> SourcedRows:
        """The patient's own appointments, in the same order as the results read: the account is
        resolved, the read is audited (a failed audit refuses it), and only then it is served.

        Personal data, so MongoDB is never a shortcut around the account check: when Supabase
        cannot be reached, the account must be ACTIVO in the MongoDB snapshot and own exactly one
        patient there, or the read is refused and audited as DENEGADA, like in the replica. The
        snapshot holds no role permissions, so the audit records the check that was possible
        (AUTORIZADA_VERIFICADA_EN_MONGO). Only that patient's appointments are read.
        """
        mongo: FallbackScreensReader | None = None
        try:
            patient_id = self._resolver.patient_for(actor_id)
        except (AccessDenied, AccountNotActive):
            self._audit_denial(actor_id, correlation_id, ip, entidad="citas")
            raise
        except psycopg.OperationalError:
            if self._fallback_screens is None:
                raise
            mongo = self._fallback_screens
        if mongo is not None:
            try:
                patient_id = mongo.patient_for(actor_id)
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
                resultado="AUTORIZADA" if mongo is None else VERIFIED_IN_MONGO,
                correlation_id=str(correlation_id),
                ip_origen=ip,
            )
        )
        if mongo is None:
            try:
                rows = self._reader.appointments_of(patient_id, actor_id, estado, limit, offset)
            except psycopg.OperationalError:
                if self._fallback_screens is None:
                    raise
                mongo = self._fallback_screens
            else:
                return SourcedRows(REPLICA_SOURCE, rows)
        return SourcedRows(MONGO_SOURCE, mongo.appointments_of(patient_id, estado, limit, offset))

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


def _catalog_rows(source: ReplicaReader | FallbackScreensReader, catalog: str) -> list[tuple]:
    """The same three catalog queries exist on both sources, with the same row shapes."""
    if catalog == "servicios":
        return source.services()
    if catalog == "especialidades":
        return source.specialties()
    return source.doctors()
