"""GET /availability filters by sede and reports each slot's consultorio and sede.

The consultorio is the agenda's, so a slot always belongs to exactly one sede. Fields the adapter
does not know are omitted, as the doctor's name is.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from flask import Flask, jsonify
from flask.testing import FlaskClient

from medicalbooking.modules.identity.application.ports import AccessProfile
from medicalbooking.modules.scheduling.application.ports import AppointmentSummary, AvailableSlot
from medicalbooking.modules.scheduling.application.use_cases import SchedulingService
from medicalbooking.modules.scheduling.presentation.routes import _summary_json, scheduling_bp
from medicalbooking.shared.domain.errors import AppError
from tests.unit.test_scheduling_service import FakeStore

NOW = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
MEDICO = "33333333-3333-4333-8333-333333333333"
SEDE = "44444444-4444-4444-8444-444444444444"
CONSULTORIO = "55555555-5555-4555-8555-555555555555"
PATH = "/api/v1/availability?desde=2026-11-11T00:00:00%2B00:00&hasta=2026-11-12T00:00:00%2B00:00"
HEADERS = {"Authorization": "Bearer t"}


@dataclass
class SedeStore(FakeStore):
    calls: list[dict] = field(default_factory=list)
    located: bool = True

    def list_available(
        self,
        start,
        end,
        medico_id,
        limit,
        especialidad_id=None,
        franja=None,
        now=None,
        duracion_min=None,
        sede_id=None,
    ):
        self.calls.append({"sede_id": sede_id})
        begin = NOW + timedelta(days=1)
        return [
            AvailableSlot(
                horario_id="h1",
                medico_id=MEDICO,
                inicio_utc=begin,
                fin_utc=begin + timedelta(minutes=30),
                consultorio_id=CONSULTORIO if self.located else None,
                consultorio_nombre="Consultorio 2" if self.located else None,
                sede_id=SEDE if self.located else None,
                sede_nombre="Sede Norte" if self.located else None,
            )
        ]


class Tokens:
    def authenticate_token(self, token: str) -> AccessProfile:
        return AccessProfile(
            user_id="p",
            status="ACTIVO",
            roles=frozenset(),
            permissions=frozenset({"citas.reservar"}),
        )


def _client(store: SedeStore) -> FlaskClient:
    app = Flask("test-availability-sede")
    app.register_blueprint(scheduling_bp)
    app.extensions["medicalbooking.identity"] = Tokens()
    app.extensions["medicalbooking.scheduling"] = SchedulingService(
        store=store, clock=lambda: NOW, hold_minutes=15
    )

    @app.errorhandler(AppError)
    def _error(error: AppError):  # noqa: ANN202
        return jsonify({"status": error.status}), error.status

    return app.test_client()


def test_sede_filter_reaches_the_store_and_defaults_to_none() -> None:
    store = SedeStore()
    client = _client(store)

    client.get(PATH, headers=HEADERS)
    client.get(PATH + f"&sede_id={SEDE}", headers=HEADERS)

    assert store.calls == [{"sede_id": None}, {"sede_id": SEDE}]


@pytest.mark.parametrize("value", ["no-uuid", "1"])
def test_invalid_sede_filter_is_422(value: str) -> None:
    response = _client(SedeStore()).get(PATH + f"&sede_id={value}", headers=HEADERS)

    assert response.status_code == 422


def test_slot_reports_its_consultorio_and_sede() -> None:
    item = _client(SedeStore()).get(PATH, headers=HEADERS).get_json()["items"][0]

    assert item["consultorio"] == {
        "id": CONSULTORIO,
        "nombre": "Consultorio 2",
        "sede": {"id": SEDE, "nombre": "Sede Norte"},
    }


def test_slot_omits_consultorio_when_the_adapter_does_not_know_it() -> None:
    item = _client(SedeStore(located=False)).get(PATH, headers=HEADERS).get_json()["items"][0]

    assert "consultorio" not in item
    assert set(item) == {"horario_id", "medico_id", "inicio_utc", "fin_utc"}


def _summary(**overrides) -> AppointmentSummary:
    start = NOW + timedelta(days=1)
    base = {
        "id": "c1",
        "estado": "PENDIENTE_PAGO",
        "inicio_utc": start,
        "fin_utc": start + timedelta(minutes=30),
    }
    base.update(overrides)
    return AppointmentSummary(**base)


def test_listing_row_carries_consultorio_and_sede_when_known() -> None:
    item = _summary_json(
        _summary(
            consultorio_id=CONSULTORIO,
            consultorio_nombre="Consultorio 2",
            sede_id=SEDE,
            sede_nombre="Sede Norte",
        )
    )

    assert item["consultorio"] == {
        "id": CONSULTORIO,
        "nombre": "Consultorio 2",
        "sede": {"id": SEDE, "nombre": "Sede Norte"},
    }


def test_listing_row_keeps_its_fields_without_a_location() -> None:
    item = _summary_json(_summary())

    assert "consultorio" not in item
    assert set(item) == {"id", "estado", "inicio", "fin"}
