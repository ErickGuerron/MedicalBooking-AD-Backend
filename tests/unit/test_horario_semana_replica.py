"""A doctor's confirmed week reaches the replicas: its free slots, and its retirement.

The week is confirmed when the administrator generates it and retired when the doctor changes
the hours it was built from. Each change is one outbox event in the same transaction, versioned
by the outbox like the declared hours, so a replayed or older event never overwrites a newer week.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime

from medicalbooking.modules.replica.application.projection_consumer import apply_event
from medicalbooking.modules.replica.infrastructure.mongo_projection import _MongoTransaction
from medicalbooking.modules.replica.infrastructure.supabase_projection import _Transaction
from medicalbooking.modules.scheduling.domain.clinic_hours import (
    confirmed_week_payload,
    retired_week_payload,
)

MEDICO = "33333333-3333-4333-8333-333333333333"
SEMANA = "2026-12-07"
SLOT = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


class _FakeSink:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.processed: set[str] = set()
        self._staged: list[tuple] = []

    @contextmanager
    def transaction(self):
        self._staged = []
        yield self
        self.calls.extend(self._staged)

    def mark_processed(self, event_id, consumer, tipo, created_at) -> bool:
        if event_id in self.processed:
            return False
        self.processed.add(event_id)
        return True

    def upsert_horario_semana(self, horario_semana, version):
        self._staged.append(("upsert_horario_semana", horario_semana, version))

    def delete_horario_semana(self, medico_id, semana, version):
        self._staged.append(("delete_horario_semana", medico_id, semana, version))


def _envelope(tipo: str, payload: dict, version: int) -> dict:
    return {
        "event_id": f"evt-{tipo}-{version}",
        "event_type": tipo,
        "aggregate_type": "medico_horario",
        "aggregate_id": MEDICO,
        "aggregate_version": version,
        "created_at": "2026-11-30T12:00:00+00:00",
        "payload": payload,
    }


def test_the_confirmed_week_lists_its_slots_in_order_with_canonical_ids() -> None:
    payload = confirmed_week_payload(
        MEDICO.upper(),
        datetime(2026, 12, 7).date(),
        datetime(2026, 11, 30, 12, tzinfo=UTC),
        [
            (
                SLOT,
                datetime(2026, 12, 7, 14, 30, tzinfo=UTC),
                datetime(2026, 12, 7, 15, tzinfo=UTC),
            ),
            (
                "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                datetime(2026, 12, 7, 14, tzinfo=UTC),
                datetime(2026, 12, 7, 14, 30, tzinfo=UTC),
            ),
        ],
    )

    week = payload["horario_semana"]
    assert week["medico_id"] == MEDICO
    assert week["semana"] == SEMANA
    assert [slot["inicio"] for slot in week["horarios"]] == [
        "2026-12-07T14:00:00+00:00",
        "2026-12-07T14:30:00+00:00",
    ]
    assert week["horarios"][0]["id"] == "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def test_a_retired_week_names_only_the_doctor_and_the_week() -> None:
    payload = retired_week_payload(MEDICO.upper(), datetime(2026, 12, 7).date())

    assert payload == {"horario_semana": {"medico_id": MEDICO, "semana": SEMANA}}


def test_the_consumer_projects_a_confirmed_week_with_its_version() -> None:
    sink = _FakeSink()
    payload = confirmed_week_payload(
        MEDICO,
        datetime(2026, 12, 7).date(),
        datetime(2026, 11, 30, 12, tzinfo=UTC),
        [(SLOT, datetime(2026, 12, 7, 14, tzinfo=UTC), datetime(2026, 12, 7, 14, 30, tzinfo=UTC))],
    )

    apply_event(_envelope("horario_semana.confirmada", payload, 42), sink, "replica")

    assert sink.calls[0][0] == "upsert_horario_semana"
    assert sink.calls[0][2] == 42
    assert sink.calls[0][1]["semana"] == SEMANA


def test_the_consumer_removes_a_retired_week_with_its_version() -> None:
    sink = _FakeSink()

    apply_event(
        _envelope(
            "horario_semana.retirada",
            retired_week_payload(MEDICO, datetime(2026, 12, 7).date()),
            43,
        ),
        sink,
        "replica",
    )

    assert sink.calls == [("delete_horario_semana", MEDICO, SEMANA, 43)]


class _Cursor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []

    def execute(self, sql: str, params=None) -> None:
        self.calls.append((sql, params))


def test_supabase_keeps_only_the_newer_version_of_a_week() -> None:
    cursor = _Cursor()
    _Transaction(cursor).upsert_horario_semana(
        {
            "medico_id": MEDICO,
            "semana": SEMANA,
            "confirmado_en": "2026-11-30T12:00:00+00:00",
            "horarios": [],
        },
        42,
    )

    sql, params = cursor.calls[0]
    assert "replica.horarios_semana" in sql
    assert "WHERE replica.horarios_semana.version < excluded.version" in sql
    assert params[-1] == 42


def test_supabase_removes_a_week_only_when_the_retirement_is_newer() -> None:
    cursor = _Cursor()
    _Transaction(cursor).delete_horario_semana(MEDICO, SEMANA, 43)

    sql, params = cursor.calls[0]
    assert "DELETE FROM replica.horarios_semana" in sql
    assert "version < %s" in sql
    assert params == (MEDICO, SEMANA, 43)


class _MongoCollection:
    def __init__(self) -> None:
        self.updates: list[tuple[dict, dict, bool]] = []
        self.deletes: list[dict] = []

    def update_one(self, filter, update, upsert=False, **kwargs) -> None:
        self.updates.append((filter, update, upsert))

    def delete_one(self, filter, **kwargs) -> None:
        self.deletes.append(filter)


class _MongoDatabase:
    def __init__(self) -> None:
        self._collections: dict[str, _MongoCollection] = {}

    def __getitem__(self, name: str) -> _MongoCollection:
        return self._collections.setdefault(name, _MongoCollection())


def test_mongo_stores_a_week_under_its_doctor_and_date_with_the_version_guard() -> None:
    database = _MongoDatabase()
    sink = _MongoTransaction(database, version=42)

    sink.upsert_horario_semana(
        {
            "medico_id": MEDICO,
            "semana": SEMANA,
            "confirmado_en": "2026-11-30T12:00:00+00:00",
            "horarios": [],
        },
        42,
    )

    filter_, update, upsert = database["horarios_semana"].updates[0]
    assert filter_ == {"_id": f"{MEDICO}:{SEMANA}", "_v": {"$lte": 42}}
    assert update["$set"]["_v"] == 42
    assert upsert is True


def test_mongo_removes_a_retired_week_only_when_not_older() -> None:
    database = _MongoDatabase()
    sink = _MongoTransaction(database, version=43)

    sink.delete_horario_semana(MEDICO, SEMANA, 43)

    assert database["horarios_semana"].deletes == [
        {"_id": f"{MEDICO}:{SEMANA}", "_v": {"$lte": 43}}
    ]
