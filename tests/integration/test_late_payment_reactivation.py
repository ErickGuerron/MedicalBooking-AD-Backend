"""A payment that arrives after its hold ended (E4) against real SQL Server.

The hold is expired by a sweep with a clock one hour ahead, as in the expiration suite. The
payment is then confirmed through the same function the webhook and the reconciliation use.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from flask import Flask
from pydantic import SecretStr
from sqlalchemy import Engine, text

from medicalbooking.app import create_app
from medicalbooking.config import Settings
from medicalbooking.modules.scheduling.infrastructure.repositories import (
    confirm_appointment_of_invoice,
)
from tests.integration.test_scheduling_api import _book, _service, _slot, _token, _user
from tests.integration.test_scheduling_expiration import _sweeper

pytestmark = pytest.mark.integration

KEY = "integration-signing-key-with-32+chars"


@pytest.fixture(scope="module")
def app(migrated_engine: Engine, test_settings: Settings) -> Iterator[Flask]:
    settings = test_settings.model_copy(update={"jwt_signing_key": SecretStr(KEY)})
    yield create_app(settings)


@pytest.fixture
def engine(app: Flask) -> Engine:
    return app.extensions["medicalbooking.engine"]


def _booked_then_expired(app: Flask, engine: Engine, patient: str, slot: str) -> str:
    """Book with a real hold, let it end, and return the appointment id."""
    booked = _book(
        app.test_client(),
        _token(app, patient),
        key=str(uuid.uuid4()),
        slot=slot,
        servicio=_service(engine),
    )
    assert booked.status_code == 201
    cita_id = booked.get_json()["id"]
    _sweeper(engine).expire_overdue_holds()
    return cita_id


def _invoice_of(engine: Engine, cita_id: str, patient: str) -> str:
    factura = str(uuid.uuid4())
    with engine.begin() as conn:
        paciente = conn.execute(
            text("SELECT id FROM pacientes WHERE usuario_id = :u"), {"u": patient}
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO facturas (id, paciente_id, subtotal, impuestos, total, moneda, "
                "estado, creada_en) VALUES "
                "(:id, :p, 25, 0, 25, 'USD', 'PENDIENTE', SYSUTCDATETIME())"
            ),
            {"id": factura, "p": paciente},
        )
        conn.execute(
            text("UPDATE facturas SET cita_id = :c WHERE id = :f"), {"c": cita_id, "f": factura}
        )
    return factura


def _confirm(engine: Engine, factura: str, cutoff: timedelta = timedelta(0)) -> bool:
    with engine.begin() as conn:
        return confirm_appointment_of_invoice(
            conn, factura, datetime.now(UTC).replace(tzinfo=None), cutoff
        )


def _until_start(engine: Engine, slot: str) -> timedelta:
    with engine.connect() as conn:
        start = conn.execute(
            text("SELECT inicio_utc FROM horarios_disponibles WHERE id = :h"), {"h": slot}
        ).scalar_one()
    return start - datetime.now(UTC).replace(tzinfo=None)


def _state(engine: Engine, cita_id: str) -> tuple[str, str]:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT c.estado, h.estado FROM citas c "
                "JOIN horarios_disponibles h ON h.id = c.horario_id WHERE c.id = :c"
            ),
            {"c": cita_id},
        ).one()
    return row[0], row[1]


def test_a_late_payment_reactivates_the_visit_when_its_slot_is_still_free(
    app: Flask, engine: Engine
) -> None:
    patient = _user(engine, "PACIENTE")
    slot = _slot(engine)
    cita_id = _booked_then_expired(app, engine, patient, slot)
    assert _state(engine, cita_id) == ("EXPIRADA", "DISPONIBLE")

    confirmed = _confirm(engine, _invoice_of(engine, cita_id, patient))

    assert confirmed is True
    assert _state(engine, cita_id) == ("CONFIRMADA", "RESERVADO")


def test_a_late_payment_leaves_an_expired_visit_alone_when_another_patient_took_the_slot(
    app: Flask, engine: Engine
) -> None:
    first = _user(engine, "PACIENTE")
    slot = _slot(engine)
    cita_id = _booked_then_expired(app, engine, first, slot)
    other = _user(engine, "PACIENTE")
    taken = _book(
        app.test_client(),
        _token(app, other),
        key=str(uuid.uuid4()),
        slot=slot,
        servicio=_service(engine),
    )
    assert taken.status_code == 201

    confirmed = _confirm(engine, _invoice_of(engine, cita_id, first))

    assert confirmed is False
    assert _state(engine, cita_id) == ("EXPIRADA", "RESERVADO")


def test_a_late_payment_inside_the_cutoff_does_not_reactivate_the_visit(
    app: Flask, engine: Engine
) -> None:
    patient = _user(engine, "PACIENTE")
    slot = _slot(engine)
    cita_id = _booked_then_expired(app, engine, patient, slot)
    cutoff = _until_start(engine, slot) + timedelta(minutes=1)

    confirmed = _confirm(engine, _invoice_of(engine, cita_id, patient), cutoff)

    assert confirmed is False
    assert _state(engine, cita_id) == ("EXPIRADA", "DISPONIBLE")


def test_a_late_payment_before_the_cutoff_still_reactivates_the_visit(
    app: Flask, engine: Engine
) -> None:
    patient = _user(engine, "PACIENTE")
    slot = _slot(engine)
    cita_id = _booked_then_expired(app, engine, patient, slot)
    cutoff = _until_start(engine, slot) - timedelta(minutes=5)

    confirmed = _confirm(engine, _invoice_of(engine, cita_id, patient), cutoff)

    assert confirmed is True
    assert _state(engine, cita_id) == ("CONFIRMADA", "RESERVADO")
