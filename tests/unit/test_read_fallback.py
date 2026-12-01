"""While SQL Server is down, GETs with a replica fallback still answer, and the breaker keeps the
other requests from waiting for the driver timeout; when the window ends, SQL Server is tried again
and the application recovers by itself."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from flask import Flask, jsonify
from sqlalchemy.exc import OperationalError

from medicalbooking.app import create_app
from medicalbooking.config import Settings
from medicalbooking.modules.replica.application.fallback_read import (
    AccessDenied,
    AccountNotActive,
    SourcedRows,
)
from medicalbooking.shared.infrastructure.read_fallback import PrimaryBreaker, register

PATIENT = uuid4()


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeReplica:
    """Stands in for FallbackReadService: the replica rows the handlers turn into JSON."""

    def __init__(self) -> None:
        self.active = True
        self.patient = True
        self.audited: list[UUID] = []

    def catalog_read(self, catalog, actor_id, correlation_id, ip) -> SourcedRows:
        if actor_id is not None and not self.active:
            raise AccountNotActive("blocked")
        rows = {
            "servicios": [(uuid4(), "Consulta médica", 30, Decimal("25.00"), "USD ", 1, False)],
            "especialidades": [(1, "Medicina general")],
            "medicos": [(uuid4(), "Bernardo", "Arriaga")],
        }[catalog]
        return SourcedRows("replica", rows)

    def appointments_read(self, actor_id, correlation_id, ip, *, estado, limit, offset):
        if not self.patient:
            raise AccessDenied("not a patient")
        self.audited.append(actor_id)
        start = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
        return SourcedRows(
            "replica",
            [
                (
                    uuid4(),
                    "CONFIRMADA",
                    start,
                    start,
                    uuid4(),
                    "Bernardo",
                    "Arriaga",
                    None,
                    None,
                    None,
                    None,
                )
            ],
        )


class FakeVerifier:
    def subject_of(self, token: str) -> str:
        if token != "valid":
            raise ValueError("bad token")
        return str(PATIENT)


def _down() -> None:
    raise OperationalError("SELECT 1", {}, Exception("08S01 connection lost"))


def _app(clock: Clock, replica: FakeReplica | None = None) -> tuple[Flask, dict[str, int]]:
    settings = Settings(_env_file=None, sqlserver_port=1, sqlserver_database="unused")
    app = create_app(settings)
    app.config["TESTING"] = False
    app.extensions["medicalbooking.primary_breaker"] = PrimaryBreaker(20, clock=clock)
    app.extensions["medicalbooking.fallback_read"] = replica or FakeReplica()
    app.extensions["medicalbooking.token_verifier"] = FakeVerifier()
    calls = {"sql": 0}
    state = {"up": False}

    def _primary() -> object:
        calls["sql"] += 1
        if not state["up"]:
            _down()
        return jsonify(items=["primary"])

    app.add_url_rule("/probe-list", "probe_list", _primary, methods=["GET", "POST"])
    app.add_url_rule("/probe-other", "probe_other", _primary, methods=["GET"])
    register("probe_list", lambda: jsonify(items=["replica"]))
    calls["state"] = state  # type: ignore[assignment]
    return app, calls


AUTH = {"Authorization": "Bearer valid"}


def test_a_get_with_a_fallback_is_answered_from_the_replica() -> None:
    app, _ = _app(Clock())

    response = app.test_client().get("/probe-list")

    assert response.status_code == 200
    assert response.get_json() == {"items": ["replica"]}


def test_while_the_breaker_is_open_sql_server_is_not_tried_again() -> None:
    app, calls = _app(Clock())
    client = app.test_client()
    client.get("/probe-list")

    other = client.get("/probe-other")
    listed = client.get("/probe-list")

    assert calls["sql"] == 1
    assert other.status_code == 503 and other.get_json()["code"] == "READ_ONLY_MODE"
    assert listed.status_code == 200 and listed.get_json() == {"items": ["replica"]}


def test_a_write_while_the_breaker_is_open_is_refused_at_once() -> None:
    app, calls = _app(Clock())
    client = app.test_client()
    client.get("/probe-list")

    response = client.post("/probe-list")

    assert response.status_code == 503
    assert response.get_json()["code"] == "READ_ONLY_MODE"
    assert calls["sql"] == 1


def test_when_the_window_ends_sql_server_is_tried_and_the_app_recovers() -> None:
    clock = Clock()
    app, calls = _app(clock)
    client = app.test_client()
    client.get("/probe-list")
    calls["state"]["up"] = True  # type: ignore[index]
    clock.now += 21

    response = client.get("/probe-other")

    assert response.status_code == 200
    assert response.get_json() == {"items": ["primary"]}
    assert calls["sql"] == 2


def test_the_probes_are_never_short_circuited() -> None:
    app, _ = _app(Clock())
    client = app.test_client()
    client.get("/probe-list")

    assert client.get("/health/live").status_code == 200


def test_a_window_of_zero_keeps_the_breaker_closed() -> None:
    breaker = PrimaryBreaker(0, clock=Clock())
    breaker.trip()

    assert breaker.is_open() is False


# ---------- the regular endpoints served from the replica ----------


@pytest.fixture
def open_app() -> tuple[Flask, FakeReplica]:
    replica = FakeReplica()
    app, _ = _app(Clock(), replica)
    app.extensions["medicalbooking.primary_breaker"].trip()
    return app, replica


def test_public_services_keep_their_shape_and_say_where_they_come_from(open_app) -> None:
    app, _ = open_app

    response = app.test_client().get("/api/v1/public/services")

    assert response.status_code == 200
    assert response.headers["X-Data-Source"] == "replica"
    item = response.get_json()["items"][0]
    assert set(item) == {
        "id",
        "nombre",
        "duracion_min",
        "precio_base",
        "moneda",
        "especialidad_id",
        "requiere_orden_medica",
    }
    assert item["precio_base"] == "25.00" and item["moneda"] == "USD"


@pytest.mark.parametrize("path", ["/api/v1/services", "/api/v1/specialties", "/api/v1/doctors"])
def test_the_catalog_needs_a_valid_token(open_app, path: str) -> None:
    app, _ = open_app

    assert app.test_client().get(path).status_code == 401


def test_the_catalog_refuses_an_account_blocked_in_the_replica(open_app) -> None:
    app, replica = open_app
    replica.active = False

    assert app.test_client().get("/api/v1/specialties", headers=AUTH).status_code == 403


def test_doctors_keep_the_fields_the_portal_reads(open_app) -> None:
    app, _ = open_app

    response = app.test_client().get("/api/v1/doctors?especialidad_id=1", headers=AUTH)

    assert response.status_code == 200
    doctor = response.get_json()["items"][0]
    assert doctor["nombre"] == "Bernardo Arriaga"
    assert doctor["especialidades"] == [] and doctor["duracion_cita_min"] == 30


def test_a_patient_reads_own_appointments_from_the_replica_audited(open_app) -> None:
    app, replica = open_app

    response = app.test_client().get("/api/v1/appointments", headers=AUTH)

    assert response.status_code == 200
    item = response.get_json()["items"][0]
    assert item["estado"] == "CONFIRMADA" and item["medico"]["nombre"] == "Bernardo Arriaga"
    assert "inicio" in item and "fin" in item
    assert replica.audited == [PATIENT]


def test_other_roles_keep_the_read_only_notice_for_appointments(open_app) -> None:
    app, replica = open_app
    replica.patient = False

    response = app.test_client().get("/api/v1/appointments", headers=AUTH)

    assert response.status_code == 503
    assert response.get_json()["code"] == "READ_ONLY_MODE"


def test_without_a_replica_configured_the_read_only_notice_stands(open_app) -> None:
    app, _ = open_app
    app.extensions["medicalbooking.fallback_read"] = None

    response = app.test_client().get("/api/v1/public/services")

    assert response.status_code == 503
    assert response.get_json()["code"] == "READ_ONLY_MODE"
