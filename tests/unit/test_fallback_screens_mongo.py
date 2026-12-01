"""The read-only screens during a Supabase outage: MongoDB Atlas is the second source.

Catalog (services, specialties, doctors): Supabase first; a connection failure there serves the
same rows from the MongoDB snapshot, marked "mongo". When the account check itself cannot reach
Supabase, the snapshot decides: ACTIVO serves, another state or a deleted account is refused, and
an account the snapshot does not hold is served audited as unverified (the schedules rule).

Own appointments are personal data: from MongoDB only when the snapshot proves the account ACTIVO
and its single patient, audited first (fail closed), and filtered by that patient only. Otherwise
the read-only notice stands.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import psycopg
import pymongo.errors
import pytest
from flask import Flask

from medicalbooking.app import create_app
from medicalbooking.config import Settings
from medicalbooking.modules.replica.application.fallback_read import (
    UNVERIFIED,
    VERIFIED_IN_MONGO,
    AccessDenied,
    AccountNotActive,
    AuditRecord,
    AuditUnavailable,
    FallbackReadService,
)
from medicalbooking.modules.replica.infrastructure.mongo_fallback_reader import MongoFallbackReader
from medicalbooking.shared.infrastructure.read_fallback import PrimaryBreaker

ACTOR = UUID("33333333-3333-4333-8333-333333333333")
PATIENT = UUID("55555555-5555-4555-8555-555555555555")
OTHER_PATIENT = UUID("66666666-6666-4666-8666-666666666666")
MEDICO = "11111111-1111-4111-8111-111111111111"
CORRELATION = UUID(int=1)
NOW = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)

SUPABASE_SERVICE = (
    "aaaaaaaa-0000-4000-8000-000000000001",
    "Consulta",
    30,
    "25.00",
    "USD",
    1,
    False,
)
MONGO_SERVICE = ("aaaaaaaa-0000-4000-8000-000000000002", "Hemograma", 20, "12.50", "USD", 2, True)
START = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
SUPABASE_CITA = (
    "cccccccc-0000-4000-8000-000000000001",
    "CONFIRMADA",
    START,
    START,
    MEDICO,
    "Ana",
    "Lopez",
    None,
    None,
    None,
    None,
)
MONGO_CITA = (
    "cccccccc-0000-4000-8000-000000000002",
    "PENDIENTE_PAGO",
    START,
    START,
    MEDICO,
    "Ana",
    "Lopez",
    "dddddddd-0000-4000-8000-000000000001",
    "Consultorio 1",
    "eeeeeeee-0000-4000-8000-000000000001",
    "Sede Norte",
)


def _supabase_down() -> psycopg.OperationalError:
    return psycopg.OperationalError("connection to db.fake.internal failed: password=fake")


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


class _Supabase:
    """The Supabase reader: account check, patient resolution and the reads."""

    def __init__(
        self,
        log: Log,
        *,
        account_error: Exception | None = None,
        read_error: Exception | None = None,
        active: bool = True,
        patient: bool = True,
    ) -> None:
        self._log = log
        self._account_error = account_error
        self._read_error = read_error
        self._active = active
        self._patient = patient

    def assert_active(self, usuario_id: UUID) -> None:
        self._log.events.append("account-supabase")
        if self._account_error is not None:
            raise self._account_error
        if not self._active:
            raise AccountNotActive("blocked in the replica")

    def patient_for(self, usuario_id: UUID) -> UUID:
        self._log.events.append("patient-supabase")
        if self._account_error is not None:
            raise self._account_error
        if not self._patient:
            raise AccessDenied("not a patient")
        return PATIENT

    def _read(self, name: str) -> None:
        self._log.events.append(f"read-supabase:{name}")
        if self._read_error is not None:
            raise self._read_error

    def services(self) -> list[tuple]:
        self._read("servicios")
        return [SUPABASE_SERVICE]

    def specialties(self) -> list[tuple]:
        self._read("especialidades")
        return [(1, "Medicina general")]

    def doctors(self) -> list[tuple]:
        self._read("medicos")
        return [(MEDICO, "Ana", "Lopez")]

    def appointments_of(self, patient_id, usuario_id, estado, limit, offset) -> list[tuple]:
        self._read("citas")
        return [SUPABASE_CITA]


class _Mongo:
    """The MongoDB snapshot reader."""

    def __init__(
        self,
        log: Log,
        *,
        account: bool | None = True,
        patient: UUID | None = PATIENT,
        error: Exception | None = None,
    ) -> None:
        self._log = log
        self._account = account
        self._patient = patient
        self._error = error
        self.appointments_for: list[UUID] = []

    def _call(self, name: str) -> None:
        self._log.events.append(f"{name}-mongo")
        if self._error is not None:
            raise self._error

    def account_active(self, usuario_id: UUID) -> bool | None:
        self._call("account")
        return self._account

    def patient_for(self, usuario_id: UUID) -> UUID:
        self._call("patient")
        if self._account is not True:
            raise AccountNotActive("not verified in the snapshot")
        if self._patient is None:
            raise AccessDenied("no patient in the snapshot")
        return self._patient

    def services(self) -> list[tuple]:
        self._call("read:servicios")
        return [MONGO_SERVICE]

    def specialties(self) -> list[tuple]:
        self._call("read:especialidades")
        return [(2, "Hematologia")]

    def doctors(self) -> list[tuple]:
        self._call("read:medicos")
        return [(MEDICO, "Ana", "Lopez")]

    def appointments_of(self, patient_id, estado, limit, offset) -> list[tuple]:
        self._call("read:citas")
        self.appointments_for.append(patient_id)
        return [MONGO_CITA]


def _service(
    log: Log, *, supabase: _Supabase, mongo: _Mongo | None, sink: _Sink | None = None
) -> FallbackReadService:
    return FallbackReadService(
        sink=sink or _Sink(log),
        reader=supabase,
        resolver=supabase,
        clock=lambda: NOW,
        fallback_screens=mongo,
    )


def _read_appointments(service: FallbackReadService):
    return service.appointments_read(
        ACTOR, CORRELATION, "10.0.0.1", estado=None, limit=20, offset=0
    )


# ---------- catalog: source order ----------


def test_catalog_supabase_up_serves_the_replica_and_never_calls_mongo() -> None:
    log = Log()
    read = _service(log, supabase=_Supabase(log), mongo=_Mongo(log)).catalog_read(
        "servicios", ACTOR, CORRELATION, None
    )

    assert (read.fuente, read.rows) == ("replica", [SUPABASE_SERVICE])
    assert log.events == ["account-supabase", "read-supabase:servicios"]


@pytest.mark.parametrize("catalog", ["servicios", "especialidades", "medicos"])
def test_catalog_supabase_read_down_serves_mongo(catalog: str) -> None:
    log = Log()
    sink = _Sink(log)
    supabase = _Supabase(log, read_error=_supabase_down())

    read = _service(log, supabase=supabase, mongo=_Mongo(log), sink=sink).catalog_read(
        catalog, ACTOR, CORRELATION, None
    )

    assert read.fuente == "mongo"
    assert log.events == ["account-supabase", f"read-supabase:{catalog}", f"read:{catalog}-mongo"]
    assert sink.records == []  # verified in the replica: the catalog is not audited


def test_public_services_need_no_account_and_fall_back_to_mongo() -> None:
    log = Log()
    supabase = _Supabase(log, read_error=_supabase_down())

    read = _service(log, supabase=supabase, mongo=_Mongo(log)).catalog_read(
        "servicios", None, CORRELATION, None
    )

    assert (read.fuente, read.rows) == ("mongo", [MONGO_SERVICE])
    assert "account-supabase" not in log.events and "account-mongo" not in log.events


def test_account_check_down_and_active_in_mongo_serves_mongo_without_audit() -> None:
    log = Log()
    sink = _Sink(log)
    supabase = _Supabase(log, account_error=_supabase_down())

    read = _service(log, supabase=supabase, mongo=_Mongo(log), sink=sink).catalog_read(
        "medicos", ACTOR, CORRELATION, None
    )

    assert read.fuente == "mongo"
    # Supabase is not tried a second time in the same request.
    assert log.events == ["account-supabase", "account-mongo", "read:medicos-mongo"]
    assert sink.records == []


def test_account_check_down_and_blocked_in_mongo_is_refused_and_reads_nothing() -> None:
    log = Log()
    supabase = _Supabase(log, account_error=_supabase_down())

    with pytest.raises(AccountNotActive):
        _service(log, supabase=supabase, mongo=_Mongo(log, account=False)).catalog_read(
            "especialidades", ACTOR, CORRELATION, None
        )

    assert log.events == ["account-supabase", "account-mongo"]


def test_account_unknown_to_mongo_is_served_audited_as_unverified_first() -> None:
    log = Log()
    sink = _Sink(log)
    supabase = _Supabase(log, account_error=_supabase_down())

    read = _service(
        log, supabase=supabase, mongo=_Mongo(log, account=None), sink=sink
    ).catalog_read("servicios", ACTOR, CORRELATION, "10.0.0.1")

    assert read.fuente == "mongo"
    assert log.events == ["account-supabase", "account-mongo", "audit", "read:servicios-mongo"]
    record = sink.records[0]
    assert (record.entidad, record.resultado, record.paciente_id) == (
        "servicios",
        UNVERIFIED,
        None,
    )


def test_account_unknown_to_mongo_and_audit_down_is_refused_and_reads_nothing() -> None:
    log = Log()
    supabase = _Supabase(log, account_error=_supabase_down())
    service = _service(
        log, supabase=supabase, mongo=_Mongo(log, account=None), sink=_Sink(log, fail=True)
    )

    with pytest.raises(AuditUnavailable):
        service.catalog_read("servicios", ACTOR, CORRELATION, None)

    assert not any(event.startswith("read") for event in log.events)


def test_catalog_both_sources_down_raises_the_mongo_failure() -> None:
    log = Log()
    supabase = _Supabase(log, read_error=_supabase_down())
    mongo = _Mongo(log, error=pymongo.errors.ServerSelectionTimeoutError("timed out"))

    with pytest.raises(pymongo.errors.ConnectionFailure):
        _service(log, supabase=supabase, mongo=mongo).catalog_read(
            "servicios", ACTOR, CORRELATION, None
        )


def test_catalog_without_mongo_keeps_the_supabase_failure() -> None:
    log = Log()

    with pytest.raises(psycopg.OperationalError):
        _service(
            log, supabase=_Supabase(log, account_error=_supabase_down()), mongo=None
        ).catalog_read("servicios", ACTOR, CORRELATION, None)


def test_a_non_connection_supabase_error_does_not_fall_back() -> None:
    log = Log()
    supabase = _Supabase(log, read_error=psycopg.ProgrammingError("syntax error"))

    with pytest.raises(psycopg.ProgrammingError):
        _service(log, supabase=supabase, mongo=_Mongo(log)).catalog_read(
            "servicios", None, CORRELATION, None
        )

    assert not any(event.endswith("-mongo") for event in log.events)


def test_blocked_in_the_replica_is_refused_without_asking_mongo() -> None:
    log = Log()

    with pytest.raises(AccountNotActive):
        _service(log, supabase=_Supabase(log, active=False), mongo=_Mongo(log)).catalog_read(
            "servicios", ACTOR, CORRELATION, None
        )

    assert log.events == ["account-supabase"]


# ---------- own appointments: source order ----------


def test_appointments_supabase_up_serves_the_replica_audited() -> None:
    log = Log()
    sink = _Sink(log)

    read = _read_appointments(_service(log, supabase=_Supabase(log), mongo=_Mongo(log), sink=sink))

    assert (read.fuente, read.rows) == ("replica", [SUPABASE_CITA])
    assert log.events == ["patient-supabase", "audit", "read-supabase:citas"]
    assert [(r.resultado, r.paciente_id) for r in sink.records] == [("AUTORIZADA", str(PATIENT))]


def test_appointments_supabase_down_verified_in_mongo_are_audited_then_read() -> None:
    log = Log()
    sink = _Sink(log)
    mongo = _Mongo(log)
    supabase = _Supabase(log, account_error=_supabase_down())

    read = _read_appointments(_service(log, supabase=supabase, mongo=mongo, sink=sink))

    assert (read.fuente, read.rows) == ("mongo", [MONGO_CITA])
    assert log.events == ["patient-supabase", "patient-mongo", "audit", "read:citas-mongo"]
    assert mongo.appointments_for == [PATIENT]
    record = sink.records[0]
    assert (record.entidad, record.resultado, record.paciente_id) == (
        "citas",
        VERIFIED_IN_MONGO,
        str(PATIENT),
    )


def test_appointments_supabase_read_down_reads_the_replica_verified_patient_in_mongo() -> None:
    log = Log()
    sink = _Sink(log)
    mongo = _Mongo(log, patient=OTHER_PATIENT)  # never consulted for the patient here
    supabase = _Supabase(log, read_error=_supabase_down())

    read = _read_appointments(_service(log, supabase=supabase, mongo=mongo, sink=sink))

    assert read.fuente == "mongo"
    assert mongo.appointments_for == [PATIENT]
    assert [r.resultado for r in sink.records] == ["AUTORIZADA"]


@pytest.mark.parametrize(
    ("account", "patient"),
    [(None, PATIENT), (False, PATIENT), (True, None)],
    ids=["account-unknown", "account-blocked", "no-patient"],
)
def test_appointments_unverifiable_in_mongo_are_refused_audited_and_unread(
    account: bool | None, patient: UUID | None
) -> None:
    log = Log()
    sink = _Sink(log)
    mongo = _Mongo(log, account=account, patient=patient)
    supabase = _Supabase(log, account_error=_supabase_down())

    with pytest.raises((AccountNotActive, AccessDenied)):
        _read_appointments(_service(log, supabase=supabase, mongo=mongo, sink=sink))

    assert mongo.appointments_for == []
    assert [(r.resultado, r.paciente_id) for r in sink.records] == [("DENEGADA", None)]


def test_appointments_audit_down_refuses_and_reads_nothing() -> None:
    log = Log()
    mongo = _Mongo(log)
    supabase = _Supabase(log, account_error=_supabase_down())
    service = _service(log, supabase=supabase, mongo=mongo, sink=_Sink(log, fail=True))

    with pytest.raises(AuditUnavailable):
        _read_appointments(service)

    assert mongo.appointments_for == []
    assert not any(event.startswith("read") for event in log.events)


def test_appointments_both_sources_down_raise() -> None:
    log = Log()
    supabase = _Supabase(log, account_error=_supabase_down())
    mongo = _Mongo(log, error=pymongo.errors.ServerSelectionTimeoutError("timed out"))

    with pytest.raises(pymongo.errors.ConnectionFailure):
        _read_appointments(_service(log, supabase=supabase, mongo=mongo))


def test_appointments_without_mongo_keep_the_supabase_failure() -> None:
    log = Log()

    with pytest.raises(psycopg.OperationalError):
        _read_appointments(
            _service(log, supabase=_Supabase(log, account_error=_supabase_down()), mongo=None)
        )


def test_not_a_patient_in_the_replica_is_refused_without_asking_mongo() -> None:
    log = Log()

    with pytest.raises(AccessDenied):
        _read_appointments(_service(log, supabase=_Supabase(log, patient=False), mongo=_Mongo(log)))

    assert log.events == ["patient-supabase", "audit"]


# ---------- HTTP: same JSON, X-Data-Source says where it came from ----------


class _Verifier:
    def subject_of(self, token: str) -> str:
        return str(ACTOR)


def _app(service: FallbackReadService) -> Flask:
    settings = Settings(_env_file=None, sqlserver_port=1, sqlserver_database="unused")
    app = create_app(settings)
    app.config["TESTING"] = False
    app.extensions["medicalbooking.fallback_read"] = service
    app.extensions["medicalbooking.token_verifier"] = _Verifier()
    breaker = PrimaryBreaker(20)
    breaker.trip()  # Azure SQL is down: the registered GETs go straight to the fallback.
    app.extensions["medicalbooking.primary_breaker"] = breaker
    return app


AUTH = {"Authorization": "Bearer fake-token"}


def test_route_services_from_mongo_keep_the_shape_and_say_mongo() -> None:
    log = Log()
    service = _service(log, supabase=_Supabase(log, read_error=_supabase_down()), mongo=_Mongo(log))

    response = _app(service).test_client().get("/api/v1/services", headers=AUTH)

    assert response.status_code == 200
    assert response.headers["X-Data-Source"] == "mongo"
    assert response.get_json() == {
        "items": [
            {
                "id": MONGO_SERVICE[0],
                "nombre": "Hemograma",
                "duracion_min": 20,
                "precio_base": "12.50",
                "moneda": "USD",
                "especialidad_id": 2,
                "requiere_orden_medica": True,
            }
        ]
    }


def test_route_catalog_from_the_replica_still_says_replica() -> None:
    log = Log()
    service = _service(log, supabase=_Supabase(log), mongo=_Mongo(log))

    response = _app(service).test_client().get("/api/v1/specialties", headers=AUTH)

    assert response.status_code == 200
    assert response.headers["X-Data-Source"] == "replica"


def test_route_catalog_blocked_in_mongo_answers_403() -> None:
    log = Log()
    supabase = _Supabase(log, account_error=_supabase_down())
    service = _service(log, supabase=supabase, mongo=_Mongo(log, account=False))

    response = _app(service).test_client().get("/api/v1/doctors", headers=AUTH)

    assert response.status_code == 403


def test_route_catalog_both_down_answers_read_only() -> None:
    log = Log()
    supabase = _Supabase(log, read_error=_supabase_down())
    mongo = _Mongo(log, error=pymongo.errors.ServerSelectionTimeoutError("db.fake:27017"))

    response = (
        _app(_service(log, supabase=supabase, mongo=mongo))
        .test_client()
        .get("/api/v1/public/services")
    )

    assert response.status_code == 503
    assert response.get_json()["code"] == "READ_ONLY_MODE"
    assert "db.fake" not in response.get_data(as_text=True)


def test_route_catalog_unverified_with_audit_down_answers_503() -> None:
    log = Log()
    supabase = _Supabase(log, account_error=_supabase_down())
    service = _service(
        log, supabase=supabase, mongo=_Mongo(log, account=None), sink=_Sink(log, fail=True)
    )

    response = _app(service).test_client().get("/api/v1/services", headers=AUTH)

    assert response.status_code == 503
    assert not any(event.startswith("read") for event in log.events)


def test_route_appointments_from_mongo_keep_the_shape_and_say_mongo() -> None:
    log = Log()
    supabase = _Supabase(log, account_error=_supabase_down())

    response = (
        _app(_service(log, supabase=supabase, mongo=_Mongo(log)))
        .test_client()
        .get("/api/v1/appointments", headers=AUTH)
    )

    assert response.status_code == 200
    assert response.headers["X-Data-Source"] == "mongo"
    assert response.get_json() == {
        "items": [
            {
                "id": MONGO_CITA[0],
                "estado": "PENDIENTE_PAGO",
                "inicio": "2026-12-01T15:00:00+00:00",
                "fin": "2026-12-01T15:00:00+00:00",
                "medico": {"id": MEDICO, "nombre": "Ana Lopez"},
                "consultorio": {
                    "id": MONGO_CITA[7],
                    "nombre": "Consultorio 1",
                    "sede": {"id": MONGO_CITA[9], "nombre": "Sede Norte"},
                },
            }
        ]
    }


def test_route_appointments_unverifiable_in_mongo_keep_the_read_only_notice() -> None:
    log = Log()
    supabase = _Supabase(log, account_error=_supabase_down())
    service = _service(log, supabase=supabase, mongo=_Mongo(log, account=None))

    response = _app(service).test_client().get("/api/v1/appointments", headers=AUTH)

    assert response.status_code == 503
    assert response.get_json()["code"] == "READ_ONLY_MODE"


def test_route_appointments_audit_down_answers_503_and_reads_nothing() -> None:
    log = Log()
    mongo = _Mongo(log)
    supabase = _Supabase(log, account_error=_supabase_down())
    service = _service(log, supabase=supabase, mongo=mongo, sink=_Sink(log, fail=True))

    response = _app(service).test_client().get("/api/v1/appointments", headers=AUTH)

    assert response.status_code == 503
    assert response.get_json().get("code") != "READ_ONLY_MODE"
    assert mongo.appointments_for == []


# ---------- MongoFallbackReader over the snapshot's documents ----------


class _Collection:
    def __init__(self, documents: list[dict]) -> None:
        self._documents = documents

    def find(self, query: dict | None = None, projection: dict | None = None, limit: int = 0):
        found = [dict(d) for d in self._documents if _matches(d, query or {})]
        return found[:limit] if limit else found

    def find_one(self, query: dict, projection: dict | None = None) -> dict | None:
        found = self.find(query, projection)
        return found[0] if found else None


def _matches(document: dict, query: dict) -> bool:
    for field, condition in query.items():
        value = document.get(field)
        if isinstance(condition, dict) and "$in" in condition:
            if value not in condition["$in"]:
                return False
        elif value != condition:
            return False
    return True


class _Database:
    def __init__(self, collections: dict[str, list[dict]]) -> None:
        self._collections = {name: _Collection(docs) for name, docs in collections.items()}

    def __getitem__(self, name: str) -> _Collection:
        return self._collections.setdefault(name, _Collection([]))


ACTOR_KEY = str(ACTOR)
BLOCKED = "77777777-7777-4777-8777-777777777777"
DELETED = "88888888-8888-4888-8888-888888888888"
TWO_PATIENTS = "99999999-9999-4999-8999-999999999999"


def _snapshot() -> _Database:
    cita = {
        "paciente_id": str(PATIENT),
        "servicio_id": MONGO_SERVICE[0],
        "estado": "CONFIRMADA",
        "_v": 3,
    }
    return _Database(
        {
            "usuarios": [
                {"_id": ACTOR_KEY, "estado": "ACTIVO", "roles": [3], "_v": 1},
                {"_id": BLOCKED, "estado": "BLOQUEADO", "roles": [3], "_v": 2},
                {"_id": TWO_PATIENTS, "estado": "ACTIVO", "roles": [3], "_v": 1},
            ],
            "tombstones": [{"_id": DELETED, "_v": 4}],
            "pacientes": [
                {"_id": str(PATIENT), "usuario_id": ACTOR_KEY, "nombre": "P", "apellido": "Q"},
                {"_id": "p-1", "usuario_id": TWO_PATIENTS},
                {"_id": "p-2", "usuario_id": TWO_PATIENTS},
            ],
            "medicos": [
                {"_id": MEDICO, "nombre": "Ana", "apellido": "Lopez", "activo": True},
                {"_id": "m-2", "nombre": "Ángel", "apellido": "alvarez", "activo": True},
                {"_id": "m-3", "nombre": "Eva", "apellido": "Rios", "activo": False},
            ],
            "citas": [
                cita
                | {
                    "_id": "c-old",
                    "inicio": "2026-11-01T14:00:00",
                    "fin": "2026-11-01T14:30:00",
                    "medico_id": MEDICO,
                },
                cita
                | {
                    "_id": "c-new",
                    "inicio": "2026-12-02T14:00:00",
                    "fin": "2026-12-02T14:30:00",
                    "estado": "CANCELADA",
                    "consultorio_id": "co-1",
                    "consultorio_nombre": "Consultorio 1",
                    "sede_id": "se-1",
                    "sede_nombre": "Sede Norte",
                },
                cita
                | {"_id": "c-other", "paciente_id": str(OTHER_PATIENT), "inicio": "2026-12-05"},
                cita | {"_id": "c-nowindow"},  # no slot window: not shown, not invented
            ],
            "servicios": [
                {
                    "_id": "s-b",
                    "nombre": "Ecografía",
                    "duracion_min": 30,
                    "precio_base": "40.00",
                    "moneda": "USD",
                    "especialidad_id": None,
                    "requiere_orden_medica": False,
                    "activo": True,
                },
                {
                    "_id": "s-a",
                    "nombre": "consulta",
                    "duracion_min": 20,
                    "precio_base": "25.00",
                    "moneda": "USD",
                    "especialidad_id": 1,
                    "requiere_orden_medica": True,
                    "activo": True,
                },
                {"_id": "s-off", "nombre": "Antigua", "activo": False},
            ],
            "especialidades": [
                {"_id": 2, "nombre": "Pediatría", "activo": True},
                {"_id": 1, "nombre": "Cardiología", "activo": True},
                {"_id": 3, "nombre": "Antigua", "activo": False},
            ],
        }
    )


def test_reader_account_states() -> None:
    reader = MongoFallbackReader(_snapshot())

    assert reader.account_active(ACTOR) is True
    assert reader.account_active(UUID(BLOCKED)) is False
    assert reader.account_active(UUID(DELETED)) is False
    assert reader.account_active(UUID(int=12345)) is None


def test_reader_resolves_only_an_active_account_with_a_single_patient() -> None:
    reader = MongoFallbackReader(_snapshot())

    assert reader.patient_for(ACTOR) == PATIENT
    with pytest.raises(AccountNotActive):
        reader.patient_for(UUID(BLOCKED))
    with pytest.raises(AccountNotActive):
        reader.patient_for(UUID(int=12345))
    with pytest.raises(AccessDenied):
        reader.patient_for(UUID(TWO_PATIENTS))


def test_reader_appointments_are_the_patients_only_newest_first_in_utc() -> None:
    rows = MongoFallbackReader(_snapshot()).appointments_of(PATIENT, None, 20, 0)

    assert [row[0] for row in rows] == ["c-new", "c-old"]
    newest, oldest = rows
    assert newest[2] == datetime(2026, 12, 2, 14, 0, tzinfo=UTC)
    assert newest[4:7] == (None, None, None)
    assert newest[7:] == ("co-1", "Consultorio 1", "se-1", "Sede Norte")
    assert oldest[4:7] == (MEDICO, "Ana", "Lopez")
    assert oldest[7:] == (None, None, None, None)


def test_reader_appointments_filter_by_state_and_page() -> None:
    reader = MongoFallbackReader(_snapshot())

    assert [r[0] for r in reader.appointments_of(PATIENT, "CONFIRMADA", 20, 0)] == ["c-old"]
    assert [r[0] for r in reader.appointments_of(PATIENT, None, 1, 1)] == ["c-old"]
    assert reader.appointments_of(UUID(int=12345), None, 20, 0) == []


def test_reader_catalog_is_active_rows_in_the_replica_order() -> None:
    reader = MongoFallbackReader(_snapshot())

    assert [row[0] for row in reader.services()] == ["s-a", "s-b"]
    assert reader.services()[0] == ("s-a", "consulta", 20, "25.00", "USD", 1, True)
    assert reader.specialties() == [(1, "Cardiología"), (2, "Pediatría")]
    assert reader.doctors() == [("m-2", "Ángel", "alvarez"), (MEDICO, "Ana", "Lopez")]
