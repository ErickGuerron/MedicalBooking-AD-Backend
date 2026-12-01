"""The regular GETs, answered from the Supabase replica while Azure SQL is down.

Each handler returns the same JSON shape as the endpoint it stands in for, so the clients need no
change, plus the header ``X-Data-Source``: ``replica`` when read from Supabase, ``mongo`` when
Supabase could not be reached either and the MongoDB Atlas snapshot answered. They run from the
application's error handler or from the open breaker (``shared.infrastructure.read_fallback``),
never as routes of their own.

* The catalog (services, specialties, doctors) is catalog text and staff names only: the public
  list needs no session; the others need a valid JWT and an ACTIVO account in the replica (or,
  with Supabase down, in the MongoDB snapshot; see FallbackReadService.catalog_read).
* A patient's own appointments go through the audited path, like the contingency results: the
  read is audited first and refused if the audit cannot be written. Other roles' listings (a
  doctor's agenda) are not replicated, so they keep answering 503 READ_ONLY_MODE. From MongoDB
  only when the snapshot itself proves the account ACTIVO and its single patient.
"""

from __future__ import annotations

import re
import uuid
from typing import Any
from uuid import UUID

from flask import Response, current_app, jsonify, request

from medicalbooking.modules.payments.domain.checkout_retry import MAX_CHECKOUT_RETRIES
from medicalbooking.modules.replica.application.fallback_read import (
    REPLICA_SOURCE,
    AccessDenied,
    AccountNotActive,
    AuditUnavailable,
    SourcedRows,
)
from medicalbooking.modules.scheduling.domain.policies import (
    DEFAULT_PAGE_SIZE,
    validate_estado,
    validate_page,
)
from medicalbooking.shared.domain.errors import (
    Forbidden,
    NotFound,
    ServiceUnavailable,
    Unauthenticated,
    ValidationFailed,
)
from medicalbooking.shared.infrastructure.read_fallback import DATA_SOURCE_HEADER, register
from medicalbooking.shared.infrastructure.read_only import READ_ONLY_CODE

# medicos.duracion_cita_min is not replicated (neither to Supabase nor to MongoDB); this is its
# SQL Server default (DF on medicos).
DEFAULT_DOCTOR_DURATION_MIN = 30
_INTEGER = re.compile(r"[0-9]{1,10}")


class _ReadOnly(ServiceUnavailable):
    """The screen has no replica: it keeps answering the read-only notice."""

    title = "Read-only mode"
    code = READ_ONLY_CODE


def _service():
    service = current_app.extensions.get("medicalbooking.fallback_read")
    if service is None:
        raise _ReadOnly("This information is temporarily unavailable. Try again shortly.")
    return service


def _actor_id() -> UUID:
    """JWT signature only; the account is checked in the replica (SQL Server is down)."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme != "Bearer" or not token:
        raise Unauthenticated("Authentication required")
    try:
        subject = current_app.extensions["medicalbooking.token_verifier"].subject_of(token)
    except Exception as error:
        raise Unauthenticated("Authentication required") from error
    return UUID(str(subject))


def _catalog(catalog: str, *, public: bool = False) -> SourcedRows:
    """The catalog rows and their source. Outside the public list the account must be active."""
    actor_id = None if public else _actor_id()
    try:
        return _service().catalog_read(catalog, actor_id, uuid.uuid4(), request.remote_addr)
    except AccountNotActive as error:
        raise Forbidden("Access to this resource is not allowed") from error
    except AuditUnavailable as error:
        # Only an unverified account is audited on the catalog, and that audit fails closed.
        raise ServiceUnavailable("The read was not served: audit is unavailable") from error


def _sourced(payload: dict[str, Any], fuente: str) -> Response:
    response = jsonify(payload)
    response.headers[DATA_SOURCE_HEADER] = fuente
    return response


def _replica(payload: dict[str, Any]) -> Response:
    """Account and billing reads: Supabase only (MongoDB holds no roles or payments)."""
    return _sourced(payload, REPLICA_SOURCE)


def _id(value: Any) -> str | None:
    return str(value).lower() if value is not None else None


def _service_json(row: tuple) -> dict[str, Any]:
    sid, nombre, duracion, precio, moneda, especialidad_id, requiere_orden = row
    return {
        "id": _id(sid),
        "nombre": nombre,
        "duracion_min": duracion,
        "precio_base": str(precio),
        "moneda": (moneda or "").strip(),
        "especialidad_id": especialidad_id,
        "requiere_orden_medica": bool(requiere_orden),
    }


def public_services() -> Response:
    read = _catalog("servicios", public=True)
    return _sourced({"items": [_service_json(row) for row in read.rows]}, read.fuente)


def services() -> Response:
    read = _catalog("servicios")
    return _sourced({"items": [_service_json(row) for row in read.rows]}, read.fuente)


def specialties() -> Response:
    read = _catalog("especialidades")
    # descripcion is not replicated (neither to Supabase nor to MongoDB): null, as before.
    items = [{"id": sid, "nombre": nombre, "descripcion": None} for sid, nombre in read.rows]
    return _sourced({"items": items}, read.fuente)


def doctors() -> Response:
    raw = request.args.get("especialidad_id")
    if raw is not None and not _INTEGER.fullmatch(raw):
        raise ValidationFailed("'especialidad_id' must be a positive integer")
    read = _catalog("medicos")
    # The doctor-specialty link is not replicated, so the list is not filtered by specialty.
    items = [
        {
            "id": _id(mid),
            "nombre": f"{nombre} {apellido}".strip(),
            "especialidades": [],
            "duracion_cita_min": DEFAULT_DOCTOR_DURATION_MIN,
            "horario_atencion": {"vigente_desde": None, "vigente_hasta": None, "dias": []},
        }
        for mid, nombre, apellido in read.rows
    ]
    return _sourced({"items": items}, read.fuente)


def _int_arg(name: str, default: int) -> int:
    raw = request.args.get(name)
    if raw is None:
        return default
    if not _INTEGER.fullmatch(raw):
        raise ValidationFailed(f"'{name}' must be an integer")
    return int(raw)


def own_appointments() -> Response:
    estado = request.args.get("estado") or None
    if estado is not None:
        validate_estado(estado)
    limit, offset = _int_arg("limit", DEFAULT_PAGE_SIZE), _int_arg("offset", 0)
    validate_page(limit, offset)
    actor_id = _actor_id()
    try:
        read = _service().appointments_read(
            actor_id,
            uuid.uuid4(),
            request.remote_addr,
            estado=estado,
            limit=limit,
            offset=offset,
        )
    except (AccessDenied, AccountNotActive) as error:
        # Not a patient (a doctor's agenda is not replicated), a blocked account, or, with
        # Supabase down, an account the MongoDB snapshot cannot vouch for.
        raise _ReadOnly(
            "This information is temporarily unavailable. Try again shortly."
        ) from error
    except AuditUnavailable as error:
        raise ServiceUnavailable("The read was not served: audit is unavailable") from error
    return _sourced({"items": [_appointment_json(row) for row in read.rows]}, read.fuente)


def _appointment_json(row: tuple) -> dict[str, Any]:
    (
        cid,
        estado,
        inicio,
        fin,
        medico_id,
        nombre,
        apellido,
        cons_id,
        cons_nombre,
        sede_id,
        sede_nombre,
    ) = row
    item: dict[str, Any] = {
        "id": _id(cid),
        "estado": estado,
        "inicio": inicio.isoformat(),
        "fin": fin.isoformat(),
    }
    if medico_id is not None:
        item["medico"] = {
            "id": _id(medico_id),
            "nombre": f"{nombre or ''} {apellido or ''}".strip(),
        }
    if cons_id is not None:
        item["consultorio"] = {
            "id": _id(cons_id),
            "nombre": cons_nombre,
            "sede": {"id": _id(sede_id), "nombre": sede_nombre},
        }
    return item


def own_profile() -> Response:
    """GET /me: roles and permissions from the replica. The e-mail is not replicated; the portal
    keeps the one it signed in with."""
    actor_id = _actor_id()
    try:
        account = _service().own_account(actor_id)
    except AccountNotActive as error:
        raise Forbidden("Access to this resource is not allowed") from error
    return _replica(
        {
            "id": str(actor_id),
            "roles": account["roles"],
            "permissions": account["permissions"],
            "nombre": account["nombre"],
            "apellido": account["apellido"],
            "correo": None,
        }
    )


def _uuid_arg(raw: str, missing: str) -> UUID:
    try:
        return UUID(raw)
    except ValueError as error:
        raise NotFound(missing) from error


def checkout_status() -> Response:
    """GET /invoices/<id>/checkout-status: the newest payment of an own invoice. The retry
    bookkeeping is not replicated, so it reads as no retries pending."""
    missing = "This invoice has no checkout attempt"
    factura_id = _uuid_arg(request.view_args["factura_id"], missing)
    actor_id = _actor_id()
    try:
        row = _service().checkout_status_for(
            actor_id, uuid.uuid4(), request.remote_addr, factura_id
        )
    except AccountNotActive as error:
        raise Forbidden("Access to this resource is not allowed") from error
    except AuditUnavailable as error:
        raise ServiceUnavailable("The read was not served: audit is unavailable") from error
    if row is None:
        raise NotFound(missing)
    pago_id, estado = row
    return _replica(
        {
            "pago_id": _id(pago_id),
            "estado": estado,
            "reintentos_realizados": 0,
            "reintentos_maximos": MAX_CHECKOUT_RETRIES,
            "reintentos_agotados": False,
            "ultimo_error_codigo": None,
            "proximo_reintento_en": None,
        }
    )


def refund_status() -> Response:
    """GET /payments/<id>/refund-status: the newest refund of an own payment (null: none)."""
    pago_id = _uuid_arg(request.view_args["pago_id"], "This payment does not exist")
    actor_id = _actor_id()
    try:
        owned, estado = _service().refund_status_for(
            actor_id, uuid.uuid4(), request.remote_addr, pago_id
        )
    except AccountNotActive as error:
        raise Forbidden("Access to this resource is not allowed") from error
    except AuditUnavailable as error:
        raise ServiceUnavailable("The read was not served: audit is unavailable") from error
    if not owned:
        raise Forbidden("Access to this resource is not allowed")
    return _replica({"estado": estado})


def register_read_fallbacks() -> None:
    """Endpoint names are ``blueprint.function`` of the regular routes."""
    register("catalog.list_public_services", public_services)
    register("catalog.list_services", services)
    register("catalog.list_specialties", specialties)
    register("catalog.list_doctors", doctors)
    register("scheduling.list_appointments", own_appointments)
    register("identity.me", own_profile)
    register("payments.checkout_status", checkout_status)
    register("payments.refund_status", refund_status)
