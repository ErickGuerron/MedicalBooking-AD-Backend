"""Supabase replica reader for fallback reads (spec 8.3, S8/S9).

Runs as replica_reader. The rule mirrors the SQL authorization (identity load_access and
laboratory _can_read_order): the account is ACTIVO, the account holds the own-results
permission through its roles, and the patient belongs to that account. Only reviewed
proposals (ACEPTADA, CORREGIDA) are returned. Both ids and the permission code travel as
bound parameters, never inside the SQL text. The checks run inside one transaction, and
any failed check raises before the results are read.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any
from uuid import UUID

from medicalbooking.modules.replica.application.fallback_read import (
    AccessDenied,
    AccountNotActive,
    PatientResults,
)
from medicalbooking.modules.replica.application.horarios_contingencia import vigente_por_medico

OWN_RESULTS_PERMISSION = "resultados.leer_propios"

_ACCOUNT_STATE = "SELECT estado FROM replica.usuarios WHERE id = %s"

_HAS_OWN_RESULTS_PERMISSION = """
SELECT 1
FROM replica.usuarios_roles ur
JOIN replica.roles_permisos rp ON rp.rol_id = ur.rol_id
JOIN replica.permisos p ON p.id = rp.permiso_id
WHERE ur.usuario_id = %s AND p.codigo = %s
LIMIT 1
"""

_PATIENT_OF_ACCOUNT = "SELECT 1 FROM replica.pacientes WHERE id = %s AND usuario_id = %s"

_ORDERS_WITH_RESULTS = """
SELECT o.id, o.fecha_orden, o.estado,
       d.id, d.estado,
       r.id, r.nombre_analito, r.valor_texto, r.valor_numerico, r.unidad,
       r.referencia_min, r.referencia_max, r.interpretacion, r.validado_en
FROM replica.ordenes_laboratorio o
LEFT JOIN replica.ordenes_laboratorio_detalle d ON d.orden_id = o.id
LEFT JOIN replica.resultados_laboratorio r ON r.detalle_orden_id = d.id
WHERE o.paciente_id = %s
ORDER BY o.fecha_orden, o.id, r.nombre_analito
"""

# Only reviewed proposals exist in the replica; the state filter repeats the rule.
_REVIEWED_PROPOSALS = """
SELECT pc.orden_id, pc.estado, pc.resumen_propuesto, pc.conclusion_medica,
       ph.tipo, ph.explicacion, ph.regla_version
FROM replica.propuestas_clinicas pc
LEFT JOIN replica.propuestas_hallazgos ph ON ph.propuesta_id = pc.id
WHERE pc.estado IN ('ACEPTADA', 'CORREGIDA')
  AND pc.orden_id IN (SELECT id FROM replica.ordenes_laboratorio WHERE paciente_id = %s)
ORDER BY pc.orden_id, ph.tipo
"""


_PATIENT_OF_USER = "SELECT id FROM replica.pacientes WHERE usuario_id = %s LIMIT 1"

# Every declared week of an active doctor that starts on or before the day; the most recent
# one per doctor is picked in Python (vigente_por_medico).
_DECLARED_WEEKS = """
SELECT m.id, m.nombre, m.apellido, v.vigente_desde, v.bloques
FROM replica.horarios_trabajo_version v
JOIN replica.medicos m ON m.id = v.medico_id
WHERE m.activo AND v.vigente_desde <= %s
"""


# Catalog and own appointments for the read-only screens (contingency of the regular GETs).
# The catalog is public staff/catalog text (RLS reader_all); citas are filtered by RLS reader_own.
_SERVICES = """
SELECT id, nombre, duracion_min, precio_base, moneda, especialidad_id, requiere_orden_medica
FROM replica.servicios WHERE activo ORDER BY nombre, id
"""
_SPECIALTIES = "SELECT id, nombre FROM replica.especialidades WHERE activo ORDER BY nombre, id"
_DOCTORS = (
    "SELECT id, nombre, apellido FROM replica.medicos WHERE activo ORDER BY apellido, nombre, id"
)
_OWN_APPOINTMENTS = """
SELECT c.id, c.estado, c.inicio, c.fin, c.medico_id, m.nombre, m.apellido,
       c.consultorio_id, c.consultorio_nombre, c.sede_id, c.sede_nombre
FROM replica.citas c
LEFT JOIN replica.medicos m ON m.id = c.medico_id
WHERE c.paciente_id = %s AND (%s::text IS NULL OR c.estado = %s)
ORDER BY c.inicio DESC, c.id
LIMIT %s OFFSET %s
"""

# Own account and own billing for the read-only screens. pacientes is visible through reader_self
# (app.usuario_id); facturas, pagos and reembolsos through reader_own on the same setting.
_OWN_ROLES = """
SELECT r.nombre FROM replica.usuarios_roles ur JOIN replica.roles r ON r.id = ur.rol_id
WHERE ur.usuario_id = %s ORDER BY r.nombre
"""
_OWN_PERMISSIONS = """
SELECT DISTINCT p.codigo FROM replica.usuarios_roles ur
JOIN replica.roles_permisos rp ON rp.rol_id = ur.rol_id
JOIN replica.permisos p ON p.id = rp.permiso_id
WHERE ur.usuario_id = %s ORDER BY p.codigo
"""
_OWN_PATIENT_NAME = "SELECT nombre, apellido FROM replica.pacientes WHERE usuario_id = %s LIMIT 1"
_LATEST_PAYMENT_OF_INVOICE = """
SELECT p.id, p.estado FROM replica.pagos p WHERE p.factura_id = %s
ORDER BY p.creado_en DESC, p.id LIMIT 1
"""
_PAYMENT_VISIBLE = "SELECT 1 FROM replica.pagos WHERE id = %s"
_LATEST_REFUND = """
SELECT estado FROM replica.reembolsos WHERE pago_id = %s ORDER BY solicitado_en DESC, id LIMIT 1
"""


def _active_session(cursor: Any, usuario_id: UUID) -> None:
    """Bind the account to the RLS session and require it to be ACTIVO in the replica."""
    cursor.execute("SELECT set_config('app.usuario_id', %s, true)", (str(usuario_id),))
    cursor.execute(_ACCOUNT_STATE, (str(usuario_id),))
    account = cursor.fetchone()
    if account is None or account[0] != "ACTIVO":
        raise AccountNotActive("account not active in the replica")


def _authorize(cursor: Any, usuario_id: UUID) -> None:
    """The rule shared by both reads: an active account holding the own-results permission."""
    cursor.execute("SELECT set_config('app.usuario_id', %s, true)", (str(usuario_id),))
    cursor.execute(_ACCOUNT_STATE, (str(usuario_id),))
    account = cursor.fetchone()
    if account is None or account[0] != "ACTIVO":
        raise AccountNotActive("account not active in the replica")
    cursor.execute(_HAS_OWN_RESULTS_PERMISSION, (str(usuario_id), OWN_RESULTS_PERMISSION))
    if cursor.fetchone() is None:
        raise AccessDenied("own-results permission missing")


class SupabaseReplicaReader:
    def __init__(self, connect: Callable[[], Any]) -> None:
        self._connect = connect

    def patient_for(self, usuario_id: UUID) -> UUID:
        """The patient of an authorized account. Raises before any patient data is read."""
        connection = self._connect()
        with connection.transaction():
            with connection.cursor() as cursor:
                _authorize(cursor, usuario_id)
                cursor.execute(_PATIENT_OF_USER, (str(usuario_id),))
                row = cursor.fetchone()
        if row is None:
            raise AccessDenied("no patient belongs to the account")
        return UUID(str(row[0]))

    def assert_active(self, usuario_id: UUID) -> None:
        """The account must be ACTIVO in the replica. Schedules need no other permission."""
        connection = self._connect()
        with connection.transaction():
            with connection.cursor() as cursor:
                cursor.execute(_ACCOUNT_STATE, (str(usuario_id),))
                account = cursor.fetchone()
        if account is None or account[0] != "ACTIVO":
            raise AccountNotActive("account not active in the replica")

    def doctor_schedules(self, on: date) -> list[dict[str, Any]]:
        """The week in force per active doctor, read through the replica_reader role (RLS open)."""
        connection = self._connect()
        with connection.transaction():
            with connection.cursor() as cursor:
                cursor.execute(_DECLARED_WEEKS, (on,))
                rows = cursor.fetchall()
        return vigente_por_medico(
            ((str(r[0]), r[1], r[2], r[3], r[4]) for r in rows),
            on=on,
        )

    def services(self) -> list[tuple]:
        """Active services: (id, nombre, duracion_min, precio_base, moneda, especialidad_id,
        requiere_orden_medica)."""
        return self._fetch_all(_SERVICES)

    def specialties(self) -> list[tuple]:
        """Active specialties: (id, nombre)."""
        return self._fetch_all(_SPECIALTIES)

    def doctors(self) -> list[tuple]:
        """Active doctors: (id, nombre, apellido)."""
        return self._fetch_all(_DOCTORS)

    def appointments_of(
        self, patient_id: UUID, usuario_id: UUID, estado: str | None, limit: int, offset: int
    ) -> list[tuple]:
        """The patient's own appointments, newest first. RLS reader_own filters by the account."""
        connection = self._connect()
        with connection.transaction():
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.paciente_id', %s, true)", (str(patient_id),))
                _authorize(cursor, usuario_id)
                cursor.execute(_OWN_APPOINTMENTS, (str(patient_id), estado, estado, limit, offset))
                return cursor.fetchall()

    def own_account(self, usuario_id: UUID) -> dict[str, Any]:
        """Roles, permission codes and, for a patient, the name. Raises for an inactive account."""
        connection = self._connect()
        with connection.transaction():
            with connection.cursor() as cursor:
                _active_session(cursor, usuario_id)
                cursor.execute(_OWN_ROLES, (str(usuario_id),))
                roles = [row[0] for row in cursor.fetchall()]
                cursor.execute(_OWN_PERMISSIONS, (str(usuario_id),))
                permissions = [row[0] for row in cursor.fetchall()]
                cursor.execute(_OWN_PATIENT_NAME, (str(usuario_id),))
                name = cursor.fetchone()
        return {
            "roles": roles,
            "permissions": permissions,
            "nombre": name[0] if name else None,
            "apellido": name[1] if name else None,
        }

    def latest_payment_of_invoice(self, usuario_id: UUID, factura_id: UUID) -> tuple | None:
        """(pago id, estado) of the newest payment of an own invoice; None when there is none
        or the invoice is not the caller's (RLS hides it)."""
        connection = self._connect()
        with connection.transaction():
            with connection.cursor() as cursor:
                _active_session(cursor, usuario_id)
                cursor.execute(_LATEST_PAYMENT_OF_INVOICE, (str(factura_id),))
                return cursor.fetchone()

    def latest_refund_of_payment(self, usuario_id: UUID, pago_id: UUID) -> tuple[bool, str | None]:
        """(the payment is the caller's, estado of its newest refund or None)."""
        connection = self._connect()
        with connection.transaction():
            with connection.cursor() as cursor:
                _active_session(cursor, usuario_id)
                cursor.execute(_PAYMENT_VISIBLE, (str(pago_id),))
                if cursor.fetchone() is None:
                    return False, None
                cursor.execute(_LATEST_REFUND, (str(pago_id),))
                row = cursor.fetchone()
        return True, row[0] if row else None

    def _fetch_all(self, sql: str) -> list[tuple]:
        connection = self._connect()
        with connection.transaction():
            with connection.cursor() as cursor:
                cursor.execute(sql)
                return cursor.fetchall()

    def results_of(self, patient_id: UUID, usuario_id: UUID) -> PatientResults:
        connection = self._connect()
        with connection.transaction():
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('app.paciente_id', %s, true)", (str(patient_id),))
                _authorize(cursor, usuario_id)
                cursor.execute(_PATIENT_OF_ACCOUNT, (str(patient_id), str(usuario_id)))
                if cursor.fetchone() is None:
                    raise AccessDenied("patient does not belong to the account")
                cursor.execute(_ORDERS_WITH_RESULTS, (str(patient_id),))
                rows = cursor.fetchall()
                cursor.execute(_REVIEWED_PROPOSALS, (str(patient_id),))
                proposal_rows = cursor.fetchall()
        return PatientResults(
            patient_id=patient_id,
            orders=_attach_diagnosis(_group(rows), proposal_rows),
        )


def _group(rows: list[tuple]) -> dict[str, dict[str, Any]]:
    orders: dict[str, dict[str, Any]] = {}
    for (
        order_id,
        fecha,
        estado,
        _detail_id,
        _detail_estado,
        result_id,
        analito,
        valor_texto,
        valor_numerico,
        unidad,
        ref_min,
        ref_max,
        interpretacion,
        validado_en,
    ) in rows:
        key = str(order_id)
        order = orders.setdefault(
            key,
            {
                "id": key,
                "fecha_orden": fecha,
                "estado": estado,
                "resultados": [],
                "diagnostico": None,
            },
        )
        if result_id is not None:
            order["resultados"].append(
                {
                    "id": str(result_id),
                    "analito": analito,
                    "valor_texto": valor_texto,
                    "valor_numerico": valor_numerico,
                    "unidad": unidad,
                    "referencia_min": ref_min,
                    "referencia_max": ref_max,
                    "interpretacion": interpretacion,
                    "validado_en": validado_en,
                }
            )
    return orders


def _attach_diagnosis(orders: dict[str, dict[str, Any]], proposal_rows: list[tuple]) -> tuple:
    for order_id, estado, resumen, conclusion, tipo, explicacion, _version in proposal_rows:
        order = orders.get(str(order_id))
        if order is None:
            continue
        diagnosis = order["diagnostico"] or {
            "estado": estado,
            # CORREGIDA: the physician's own text.
            # ACEPTADA: the machine text the physician accepted.
            "conclusion": conclusion if estado == "CORREGIDA" else resumen,
            "hallazgos": [],
        }
        if tipo is not None:
            diagnosis["hallazgos"].append({"tipo": tipo, "explicacion": explicacion})
        order["diagnostico"] = diagnosis
    return tuple(orders.values())
