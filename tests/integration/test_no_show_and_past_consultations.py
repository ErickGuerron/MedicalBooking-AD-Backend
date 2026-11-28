"""No-show marking and the patient's past consultations, against real SQL Server."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from flask import Flask
from pydantic import SecretStr
from sqlalchemy import Engine, text

from medicalbooking.app import create_app
from medicalbooking.config import Settings
from tests.integration.test_lab_api import _doctor, _patient_id
from tests.integration.test_scheduling_api import KEY, _token, _user

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def app(migrated_engine: Engine, test_settings: Settings) -> Iterator[Flask]:
    settings = test_settings.model_copy(update={"jwt_signing_key": SecretStr(KEY)})
    yield create_app(settings)


@pytest.fixture
def engine(app: Flask) -> Engine:
    return app.extensions["medicalbooking.engine"]


def _cita_at(engine: Engine, doctor_user: str, patient_id: str, estado: str, minutes: int) -> str:
    """An appointment of the doctor's own agenda whose slot starts ``minutes`` from now (negative
    means it already started)."""
    cita_id = str(uuid.uuid4())
    with engine.begin() as conn:
        medico = conn.execute(
            text("SELECT id FROM medicos WHERE usuario_id = :u"), {"u": doctor_user}
        ).scalar_one()
        sede, consultorio, agenda, slot, servicio = (str(uuid.uuid4()) for _ in range(5))
        conn.execute(text("INSERT INTO sedes (id, nombre) VALUES (:s, N'Sede NS')"), {"s": sede})
        conn.execute(
            text("INSERT INTO consultorios (id, sede_id, nombre) VALUES (:c, :s, N'C-NS')"),
            {"c": consultorio, "s": sede},
        )
        conn.execute(
            text(
                "INSERT INTO agendas (id, medico_id, consultorio_id, fecha_inicio) "
                "VALUES (:a, :m, :c, CAST(SYSUTCDATETIME() AS date))"
            ),
            {"a": agenda, "m": medico, "c": consultorio},
        )
        conn.execute(
            text(
                "INSERT INTO horarios_disponibles (id, agenda_id, inicio_utc, fin_utc, estado) "
                "VALUES (:h, :a, DATEADD(minute, :m, SYSUTCDATETIME()), "
                "DATEADD(minute, :m2, SYSUTCDATETIME()), 'RESERVADO')"
            ),
            {"h": slot, "a": agenda, "m": minutes, "m2": minutes + 30},
        )
        conn.execute(
            text(
                "INSERT INTO servicios_medicos (id, nombre, duracion_min, precio_base) "
                "VALUES (:s, N'Consulta NS', 30, 25.00)"
            ),
            {"s": servicio},
        )
        conn.execute(
            text(
                "INSERT INTO citas (id, paciente_id, horario_id, servicio_id, estado, "
                "reservada_en, clave_idempotencia) "
                "VALUES (:c, :p, :h, :s, :estado, SYSUTCDATETIME(), :k)"
            ),
            {
                "c": cita_id,
                "p": patient_id,
                "h": slot,
                "s": servicio,
                "estado": estado,
                "k": f"k-{cita_id}",
            },
        )
    return cita_id


def _estado(engine: Engine, cita_id: str) -> str:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT estado FROM citas WHERE id = :c"), {"c": cita_id}
        ).scalar_one()


def _no_show(client, headers, cita: str):
    return client.post(f"/api/v1/appointments/{cita}/no-show", headers=headers)


def _setup(app: Flask, engine: Engine, estado: str, minutes: int):
    patient = _user(engine, "PACIENTE")
    patient_id = _patient_id(engine, patient)
    doctor = _doctor(engine)
    cita = _cita_at(engine, doctor, patient_id, estado, minutes)
    return patient, patient_id, doctor, cita


def test_doctor_marks_a_started_confirmed_appointment_as_no_show(app, engine) -> None:
    _, _, doctor, cita = _setup(app, engine, "CONFIRMADA", minutes=-10)
    response = _no_show(app.test_client(), _token(app, doctor), cita)

    assert response.status_code == 200, response.get_json()
    assert response.get_json() == {"id": cita, "estado": "NO_ASISTIO"}
    assert _estado(engine, cita) == "NO_ASISTIO"
    with engine.connect() as conn:
        audit = conn.execute(
            text(
                "SELECT COUNT(*) FROM auditoria_accesos "
                "WHERE entidad_id = :c AND accion = 'marcar_no_asistio'"
            ),
            {"c": cita},
        ).scalar_one()
        history = conn.execute(
            text(
                "SELECT estado_anterior, estado_nuevo FROM historial_estados_cita "
                "WHERE cita_id = :c"
            ),
            {"c": cita},
        ).all()
    assert audit == 1
    assert [tuple(row) for row in history] == [("CONFIRMADA", "NO_ASISTIO")]


def test_no_show_is_refused_before_the_slot_starts(app, engine) -> None:
    _, _, doctor, cita = _setup(app, engine, "CONFIRMADA", minutes=60)
    response = _no_show(app.test_client(), _token(app, doctor), cita)

    assert response.status_code == 409
    assert _estado(engine, cita) == "CONFIRMADA"


def test_no_show_is_refused_for_a_cancelled_appointment(app, engine) -> None:
    _, _, doctor, cita = _setup(app, engine, "CANCELADA", minutes=-10)
    response = _no_show(app.test_client(), _token(app, doctor), cita)

    assert response.status_code == 409
    assert _estado(engine, cita) == "CANCELADA"


def test_a_patient_cannot_mark_a_no_show(app, engine) -> None:
    patient, _, _, cita = _setup(app, engine, "CONFIRMADA", minutes=-10)
    response = _no_show(app.test_client(), _token(app, patient), cita)

    assert response.status_code == 403
    assert _estado(engine, cita) == "CONFIRMADA"


def test_closed_consultations_are_listed_for_the_treating_doctor(app, engine) -> None:
    patient, patient_id, doctor, cita = _setup(app, engine, "CONFIRMADA", minutes=-10)
    client = app.test_client()
    headers = _token(app, doctor)

    assert client.get(
        f"/api/v1/patients/{patient_id}/historia/consultas", headers=headers
    ).get_json() == {"items": []}
    closed = client.post(
        f"/api/v1/appointments/{cita}/consultation/close",
        json={"observaciones": "Faringitis aguda", "plan_tratamiento": "Reposo y líquidos"},
        headers=headers,
    )
    assert closed.status_code == 200, closed.get_json()

    listing = client.get(f"/api/v1/patients/{patient_id}/historia/consultas", headers=headers)
    assert listing.status_code == 200, listing.get_json()
    [item] = listing.get_json()["items"]
    assert item["cita_id"] == cita
    assert item["observaciones"] == "Faringitis aguda"
    assert item["plan_tratamiento"] == "Reposo y líquidos"
    assert item["fin_atencion"] is not None
    assert item["medico"]["registro_profesional"]
    assert item["medico"]["nombre"]


def test_another_patient_cannot_read_someone_elses_past_consultations(app, engine) -> None:
    _, patient_id, _, _ = _setup(app, engine, "CONFIRMADA", minutes=-10)
    stranger = _user(engine, "PACIENTE")
    response = app.test_client().get(
        f"/api/v1/patients/{patient_id}/historia/consultas", headers=_token(app, stranger)
    )

    assert response.status_code == 403
