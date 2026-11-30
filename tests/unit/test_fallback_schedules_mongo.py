"""Doctors' work hours during a Supabase outage: MongoDB Atlas is the second source.

The order stays the same as before: the account is checked on the primary reader, the read is
audited (a failed audit refuses it), and only then the schedules are read. When the Supabase read
fails with a connection error, the same information is read from the MongoDB snapshot and marked
with fuente "mongo". Any other error propagates unchanged. A MongoDB connection failure answers
503 DEPENDENCY_UNAVAILABLE through the shared handler, without driver messages.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID

import psycopg
import pymongo.errors
import pytest
from flask import Flask

from medicalbooking.app import create_app
from medicalbooking.config import Settings
from medicalbooking.modules.replica.application.fallback_read import (
    AccountNotActive,
    AuditRecord,
    AuditUnavailable,
    FallbackReadService,
)
from medicalbooking.shared.infrastructure.read_only import DEPENDENCY_DETAIL

ROUTE = "/api/v1/contingencia/horarios-medicos"
MEDICO_A = "11111111-1111-4111-8111-111111111111"
MEDICO_B = "22222222-2222-4222-8222-222222222222"
ACTOR = UUID("33333333-3333-4333-8333-333333333333")
CORRELATION = UUID(int=1)
NOW = datetime(2026, 11, 23, 15, 0, tzinfo=UTC)
ON = date(2026, 11, 23)
BLOQUES = [{"dia_semana": 0, "inicio": "08:00:00", "fin": "10:00:00"}]
FAKE_HOST = "db.fake-mongo-host.internal"
FAKE_PASSWORD = "s3cret-fake-pass"

SUPABASE_ROWS = [
    {
        "medico_id": MEDICO_A,
        "nombre": "Ana",
        "apellido": "Lopez",
        "vigente_desde": "2026-11-02",
        "bloques": BLOQUES,
    }
]
MONGO_ROWS = [
    {
        "medico_id": MEDICO_B,
        "nombre": "Luis",
        "apellido": "Perez",
        "vigente_desde": "2026-11-16",
        "bloques": BLOQUES,
    }
]


class Log:
    def __init__(self) -> None:
        self.events: list[str] = []


class _Sink:
    def __init__(self, log: Log, fail: bool = False) -> None:
        self.records: list[AuditRecord] = []
        self._log = log
        self._fail = fail

    def append(self, record: AuditRecord) -> None:
        self._log.events.append("audit")
        if self._fail:
            raise AuditUnavailable("audit store down")
        self.records.append(record)


class _SupabaseSchedules:
    """Primary reader: the account check and the Supabase read."""

    def __init__(
        self,
        log: Log,
        *,
        read_error: Exception | None = None,
        active: bool = True,
        account_error: Exception | None = None,
    ):
        self.read_on: list[date] = []
        self._log = log
        self._read_error = read_error
        self._active = active
        self._account_error = account_error

    def assert_active(self, usuario_id: UUID) -> None:
        self._log.events.append("account")
        if self._account_error is not None:
            raise self._account_error
        if not self._active:
            raise AccountNotActive("account not active in the replica")

    def doctor_schedules(self, on: date) -> list[dict]:
        self._log.events.append("read-supabase")
        self.read_on.append(on)
        if self._read_error is not None:
            raise self._read_error
        return SUPABASE_ROWS


class _MongoSchedules:
    def __init__(self, log: Log, *, error: Exception | None = None) -> None:
        self.calls: list[date] = []
        self._log = log
        self._error = error

    def doctor_schedules(self, on: date) -> list[dict]:
        self._log.events.append("read-mongo")
        self.calls.append(on)
        if self._error is not None:
            raise self._error
        return MONGO_ROWS


class _Resolver:
    def patient_for(self, usuario_id: UUID) -> UUID:  # pragma: no cover - not used here
        raise AssertionError("the schedules read does not resolve a patient")


def _service(
    log: Log,
    *,
    supabase: _SupabaseSchedules,
    mongo: _MongoSchedules | None,
    sink: _Sink | None = None,
) -> FallbackReadService:
    return FallbackReadService(
        sink=sink or _Sink(log),
        reader=supabase,
        resolver=_Resolver(),
        clock=lambda: NOW,
        fallback_schedules=mongo,
    )


def _supabase_down() -> psycopg.OperationalError:
    return psycopg.OperationalError(f"connection to {FAKE_HOST} failed: password={FAKE_PASSWORD}")


# --- service: source selection and order -------------------------------------------------------


def test_supabase_up_serves_the_replica_and_never_calls_mongo() -> None:
    log = Log()
    mongo = _MongoSchedules(log)

    result = _service(log, supabase=_SupabaseSchedules(log), mongo=mongo).schedules_read(
        ACTOR, CORRELATION, None
    )

    assert result.fuente == "replica"
    assert result.medicos == SUPABASE_ROWS
    assert mongo.calls == []


def test_supabase_down_serves_the_same_information_from_mongo() -> None:
    log = Log()
    mongo = _MongoSchedules(log)
    supabase = _SupabaseSchedules(log, read_error=_supabase_down())

    result = _service(log, supabase=supabase, mongo=mongo).schedules_read(
        ACTOR, CORRELATION, "10.0.0.1"
    )

    assert result.fuente == "mongo"
    assert result.medicos == MONGO_ROWS
    assert mongo.calls == [ON]


def test_order_is_account_then_audit_then_primary_read_then_mongo() -> None:
    log = Log()
    supabase = _SupabaseSchedules(log, read_error=_supabase_down())

    _service(log, supabase=supabase, mongo=_MongoSchedules(log)).schedules_read(
        ACTOR, CORRELATION, None
    )

    assert log.events == ["account", "audit", "read-supabase", "read-mongo"]


def test_a_mongo_read_is_audited_like_any_other_schedules_read() -> None:
    log = Log()
    sink = _Sink(log)
    supabase = _SupabaseSchedules(log, read_error=_supabase_down())

    _service(log, supabase=supabase, mongo=_MongoSchedules(log), sink=sink).schedules_read(
        ACTOR, CORRELATION, None
    )

    assert [(r.accion, r.entidad, r.resultado) for r in sink.records] == [
        ("READ_CONTINGENCY", "horario_trabajo", "AUTORIZADA")
    ]


def test_supabase_down_and_audit_down_refuses_and_reads_nothing() -> None:
    log = Log()
    mongo = _MongoSchedules(log)
    supabase = _SupabaseSchedules(log, read_error=_supabase_down())

    with pytest.raises(AuditUnavailable):
        _service(log, supabase=supabase, mongo=mongo, sink=_Sink(log, fail=True)).schedules_read(
            ACTOR, CORRELATION, None
        )

    assert supabase.read_on == []
    assert mongo.calls == []


def test_supabase_down_and_mongo_down_raises_the_connection_failure() -> None:
    log = Log()
    mongo = _MongoSchedules(
        log, error=pymongo.errors.ServerSelectionTimeoutError(f"{FAKE_HOST}: timed out")
    )
    supabase = _SupabaseSchedules(log, read_error=_supabase_down())

    with pytest.raises(pymongo.errors.ConnectionFailure):
        _service(log, supabase=supabase, mongo=mongo).schedules_read(ACTOR, CORRELATION, None)


def test_a_non_connection_supabase_error_propagates_and_mongo_is_not_called() -> None:
    log = Log()
    mongo = _MongoSchedules(log)
    supabase = _SupabaseSchedules(log, read_error=psycopg.ProgrammingError("syntax error"))

    with pytest.raises(psycopg.ProgrammingError):
        _service(log, supabase=supabase, mongo=mongo).schedules_read(ACTOR, CORRELATION, None)

    assert mongo.calls == []


def test_without_a_mongo_reader_the_supabase_connection_failure_propagates() -> None:
    log = Log()
    supabase = _SupabaseSchedules(log, read_error=_supabase_down())

    with pytest.raises(psycopg.OperationalError):
        _service(log, supabase=supabase, mongo=None).schedules_read(ACTOR, CORRELATION, None)


def test_an_inactive_account_is_refused_before_any_source_is_read() -> None:
    log = Log()
    mongo = _MongoSchedules(log)

    with pytest.raises(AccountNotActive):
        _service(log, supabase=_SupabaseSchedules(log, active=False), mongo=mongo).schedules_read(
            ACTOR, CORRELATION, None
        )

    assert mongo.calls == []


# --- HTTP contract -----------------------------------------------------------------------------


class _Verifier:
    def subject_of(self, token: str) -> str:
        return str(ACTOR)


def _app(service: FallbackReadService) -> Flask:
    settings = Settings(_env_file=None, sqlserver_port=1, sqlserver_database="unused")
    app = create_app(settings)
    app.config["TESTING"] = False
    app.extensions["medicalbooking.fallback_read"] = service
    app.extensions["medicalbooking.token_verifier"] = _Verifier()
    return app


def _get(service: FallbackReadService):
    return _app(service).test_client().get(ROUTE, headers={"Authorization": "Bearer fake-token"})


def test_route_reports_mongo_as_the_source_when_supabase_is_down() -> None:
    log = Log()
    service = _service(
        log,
        supabase=_SupabaseSchedules(log, read_error=_supabase_down()),
        mongo=_MongoSchedules(log),
    )

    response = _get(service)

    assert response.status_code == 200
    assert response.get_json()["fuente"] == "mongo"
    assert response.get_json()["medicos"][0]["medico_id"] == MEDICO_B


def test_route_reports_replica_when_supabase_is_up() -> None:
    log = Log()
    service = _service(log, supabase=_SupabaseSchedules(log), mongo=_MongoSchedules(log))

    response = _get(service)

    assert response.status_code == 200
    assert response.get_json()["fuente"] == "replica"


def test_mongo_down_answers_503_dependency_unavailable_without_driver_message() -> None:
    log = Log()
    mongo_error = pymongo.errors.ServerSelectionTimeoutError(
        f"{FAKE_HOST}:27017: password={FAKE_PASSWORD}"
    )
    service = _service(
        log,
        supabase=_SupabaseSchedules(log, read_error=_supabase_down()),
        mongo=_MongoSchedules(log, error=mongo_error),
    )

    response = _get(service)

    assert response.status_code == 503
    body = response.get_json()
    assert body["code"] == "DEPENDENCY_UNAVAILABLE"
    assert body["detail"] == DEPENDENCY_DETAIL
    text = response.get_data(as_text=True)
    assert FAKE_HOST not in text
    assert FAKE_PASSWORD not in text


def test_audit_down_during_an_outage_answers_503_and_reads_nothing() -> None:
    log = Log()
    supabase = _SupabaseSchedules(log, read_error=_supabase_down())
    mongo = _MongoSchedules(log)
    service = _service(log, supabase=supabase, mongo=mongo, sink=_Sink(log, fail=True))

    response = _get(service)

    assert response.status_code == 503
    assert supabase.read_on == []
    assert mongo.calls == []


def test_a_non_connection_supabase_error_still_answers_500_and_skips_mongo() -> None:
    log = Log()
    mongo = _MongoSchedules(log)
    supabase = _SupabaseSchedules(log, read_error=psycopg.ProgrammingError("syntax error"))

    response = _get(_service(log, supabase=supabase, mongo=mongo))

    assert response.status_code == 500
    assert response.get_json().get("code") is None
    assert mongo.calls == []


# --- MongoDB reader: the same information as the Supabase query ---------------------------------


class _Collection:
    def __init__(self, documents: list[dict]) -> None:
        self._documents = documents

    def find(self, query: dict | None = None, projection: dict | None = None) -> list[dict]:
        return [dict(d) for d in self._documents if _matches(d, query or {})]


def _matches(document: dict, query: dict) -> bool:
    for field, condition in query.items():
        value = document.get(field)
        if isinstance(condition, dict) and "$lte" in condition:
            if value is None or value > condition["$lte"]:
                return False
        elif value != condition:
            return False
    return True


class _Database:
    def __init__(self, collections: dict[str, list[dict]]) -> None:
        self._collections = {name: _Collection(docs) for name, docs in collections.items()}

    def __getitem__(self, name: str) -> _Collection:
        return self._collections[name]


def _declared_hours_database() -> _Database:
    return _Database(
        {
            "medicos": [
                {"_id": MEDICO_A, "nombre": "Ana", "apellido": "Lopez", "activo": True},
                {"_id": MEDICO_B, "nombre": "Luis", "apellido": "Perez", "activo": True},
                {
                    "_id": "44444444-4444-4444-8444-444444444444",
                    "nombre": "Eva",
                    "apellido": "Rios",
                    "activo": False,
                },
            ],
            "horarios_trabajo": [
                {
                    "_id": f"{MEDICO_A}:2026-11-02",
                    "medico_id": MEDICO_A,
                    "vigente_desde": "2026-11-02",
                    "bloques": BLOQUES,
                    "_v": 1,
                },
                {
                    "_id": f"{MEDICO_A}:2026-11-30",
                    "medico_id": MEDICO_A,
                    "vigente_desde": "2026-11-30",
                    "bloques": [],
                    "_v": 2,
                },
                {
                    "_id": f"{MEDICO_B}:2026-11-16",
                    "medico_id": MEDICO_B,
                    "vigente_desde": "2026-11-16",
                    "bloques": BLOQUES,
                    "_v": 1,
                },
                {
                    "_id": "44444444-4444-4444-8444-444444444444:2026-11-02",
                    "medico_id": "44444444-4444-4444-8444-444444444444",
                    "vigente_desde": "2026-11-02",
                    "bloques": BLOQUES,
                    "_v": 1,
                },
            ],
        }
    )


def test_mongo_reader_returns_the_week_in_force_per_active_doctor() -> None:
    from medicalbooking.modules.replica.infrastructure.mongo_schedules_reader import (
        MongoScheduleReader,
    )

    schedules = MongoScheduleReader(_declared_hours_database()).doctor_schedules(ON)

    assert schedules == [
        {
            "medico_id": MEDICO_A,
            "nombre": "Ana",
            "apellido": "Lopez",
            "vigente_desde": "2026-11-02",
            "bloques": BLOQUES,
        },
        {
            "medico_id": MEDICO_B,
            "nombre": "Luis",
            "apellido": "Perez",
            "vigente_desde": "2026-11-16",
            "bloques": BLOQUES,
        },
    ]


def test_mongo_reader_uses_the_week_that_starts_on_the_day() -> None:
    from medicalbooking.modules.replica.infrastructure.mongo_schedules_reader import (
        MongoScheduleReader,
    )

    schedules = MongoScheduleReader(_declared_hours_database()).doctor_schedules(date(2026, 11, 30))

    assert schedules[0]["vigente_desde"] == "2026-11-30"
    assert schedules[0]["bloques"] == []


def test_mongo_reader_leaves_out_inactive_doctors() -> None:
    from medicalbooking.modules.replica.infrastructure.mongo_schedules_reader import (
        MongoScheduleReader,
    )

    schedules = MongoScheduleReader(_declared_hours_database()).doctor_schedules(ON)

    assert "44444444-4444-4444-8444-444444444444" not in {s["medico_id"] for s in schedules}


# --- account check cannot reach Supabase (approved option C) -----------------------------------
# The endpoint already verified the JWT signature. Schedules are staff data only. The audit is
# still required, and it records that the account was not verified against the replica.


def test_account_check_down_with_mongo_fallback_serves_mongo_and_audits_unverified() -> None:
    log = Log()
    sink = _Sink(log)
    supabase = _SupabaseSchedules(log, account_error=_supabase_down(), read_error=_supabase_down())

    result = _service(log, supabase=supabase, mongo=_MongoSchedules(log), sink=sink).schedules_read(
        ACTOR, CORRELATION, "10.0.0.1"
    )

    assert result.fuente == "mongo"
    assert result.medicos == MONGO_ROWS
    assert [r.resultado for r in sink.records] == ["AUTORIZADA_SIN_VERIFICAR_CUENTA"]
    assert [r.entidad for r in sink.records] == ["horario_trabajo"]


def test_route_answers_200_from_mongo_when_the_account_check_cannot_reach_supabase() -> None:
    log = Log()
    sink = _Sink(log)
    supabase = _SupabaseSchedules(log, account_error=_supabase_down(), read_error=_supabase_down())

    response = _get(_service(log, supabase=supabase, mongo=_MongoSchedules(log), sink=sink))

    assert response.status_code == 200
    assert response.get_json()["fuente"] == "mongo"
    assert [r.resultado for r in sink.records] == ["AUTORIZADA_SIN_VERIFICAR_CUENTA"]


def test_audit_down_when_the_account_is_unverified_refuses_and_reads_nothing() -> None:
    log = Log()
    supabase = _SupabaseSchedules(log, account_error=_supabase_down(), read_error=_supabase_down())
    mongo = _MongoSchedules(log)
    service = _service(log, supabase=supabase, mongo=mongo, sink=_Sink(log, fail=True))

    with pytest.raises(AuditUnavailable):
        service.schedules_read(ACTOR, CORRELATION, None)

    assert supabase.read_on == []
    assert mongo.calls == []


def test_route_answers_503_and_reads_nothing_when_audit_is_down_during_the_unverified_path() -> (
    None
):
    log = Log()
    supabase = _SupabaseSchedules(log, account_error=_supabase_down(), read_error=_supabase_down())
    mongo = _MongoSchedules(log)

    response = _get(_service(log, supabase=supabase, mongo=mongo, sink=_Sink(log, fail=True)))

    assert response.status_code == 503
    assert supabase.read_on == []
    assert mongo.calls == []


def test_account_check_down_without_mongo_fallback_propagates_and_audits_nothing() -> None:
    log = Log()
    sink = _Sink(log)
    supabase = _SupabaseSchedules(log, account_error=_supabase_down())

    with pytest.raises(psycopg.OperationalError):
        _service(log, supabase=supabase, mongo=None, sink=sink).schedules_read(
            ACTOR, CORRELATION, None
        )

    assert sink.records == []
    assert supabase.read_on == []


def test_route_answers_503_dependency_unavailable_without_mongo_fallback() -> None:
    log = Log()
    supabase = _SupabaseSchedules(log, account_error=_supabase_down())

    response = _get(_service(log, supabase=supabase, mongo=None))

    assert response.status_code == 503
    assert response.get_json()["code"] == "DEPENDENCY_UNAVAILABLE"


def test_supabase_up_keeps_the_verified_audit_record() -> None:
    log = Log()
    sink = _Sink(log)

    _service(log, supabase=_SupabaseSchedules(log), mongo=_MongoSchedules(log), sink=sink)
    _service(log, supabase=_SupabaseSchedules(log), mongo=None, sink=sink).schedules_read(
        ACTOR, CORRELATION, None
    )

    assert [r.resultado for r in sink.records] == ["AUTORIZADA"]


def test_inactive_account_with_supabase_up_is_still_403_and_audited_as_denied() -> None:
    log = Log()
    sink = _Sink(log)
    service = _service(
        log, supabase=_SupabaseSchedules(log, active=False), mongo=_MongoSchedules(log), sink=sink
    )

    response = _get(service)

    assert response.status_code == 403
    assert [r.resultado for r in sink.records] == ["DENEGADA"]
    assert [r.entidad for r in sink.records] == ["horario_trabajo"]
