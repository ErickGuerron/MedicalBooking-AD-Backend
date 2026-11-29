"""The replica's appointments carry the consultorio and sede of their agenda, like the doctor.

The place is part of the directory (it changes only when the agenda changes), so it reaches the
replica the same way the doctor does: a directory sync sets it per appointment, and an event
without it keeps the value the replica already has.
"""

from __future__ import annotations

from medicalbooking.modules.replica.application.directory_sync import (
    DirectorySnapshot,
    replace_directory,
)
from medicalbooking.modules.replica.infrastructure.supabase_projection import _Transaction

CITA = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CONSULTORIO = "11111111-1111-4111-8111-111111111111"
SEDE = "22222222-2222-4222-8222-222222222222"
CONSULTORIO_NOMBRE = "Consultorio 2"
SEDE_NOMBRE = "Sede Norte"


class _Cursor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []

    def execute(self, sql: str, params=None) -> None:
        self.calls.append((sql, params))


def test_an_event_without_the_place_keeps_the_place_the_replica_already_has() -> None:
    cursor = _Cursor()
    _Transaction(cursor).upsert_cita(
        {
            "id": CITA,
            "paciente_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            "servicio_id": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
            "estado": "RESERVADA",
            "reservada_en": "2026-11-15T10:00:00+00:00",
            "inicio": "2026-11-18T14:30:00+00:00",
            "fin": "2026-11-18T15:00:00+00:00",
        }
    )

    # The event never names the place: the directory sets it, so an event leaves it alone.
    sql, _ = cursor.calls[0]
    assert "consultorio" not in sql
    assert "sede" not in sql


class _MongoCollection:
    def __init__(self) -> None:
        self.updates: list[tuple[dict, dict]] = []

    def update_one(self, filter, update, session=None) -> None:
        self.updates.append((filter, update))

    def delete_many(self, filter, session=None) -> None:
        return None

    def insert_many(self, documents, session=None) -> None:
        return None


class _MongoDatabase:
    def __init__(self) -> None:
        self._collections: dict[str, _MongoCollection] = {}
        self.client = self

    def __getitem__(self, name: str) -> _MongoCollection:
        return self._collections.setdefault(name, _MongoCollection())

    def start_session(self):
        from contextlib import contextmanager

        @contextmanager
        def _session():
            yield self

        return _session()

    def start_transaction(self):
        from contextlib import contextmanager

        @contextmanager
        def _transaction():
            yield

        return _transaction()


def test_the_mongo_appointment_document_receives_the_place() -> None:
    from medicalbooking.modules.replica.infrastructure.mongo_directory import (
        replace_directory_mongo,
    )

    database = _MongoDatabase()
    snapshot = DirectorySnapshot(
        especialidades=(),
        medicos=(),
        servicios=(),
        citas_medico=(),
        citas_lugar=((CITA, CONSULTORIO, CONSULTORIO_NOMBRE, SEDE, SEDE_NOMBRE),),
    )

    replace_directory_mongo(snapshot, database)

    assert database["citas"].updates == [
        (
            {"_id": CITA},
            {
                "$set": {
                    "consultorio_id": CONSULTORIO,
                    "consultorio_nombre": CONSULTORIO_NOMBRE,
                    "sede_id": SEDE,
                    "sede_nombre": SEDE_NOMBRE,
                }
            },
        )
    ]


def test_a_directory_sync_sets_the_place_of_each_appointment() -> None:
    written: list[tuple[str, tuple]] = []

    class _Conn:
        def execute(self, sql: str, params=None) -> None:
            written.append((sql, params))

    class _Target:
        def __init__(self) -> None:
            self.conn = _Conn()

        def transaction(self):
            from contextlib import contextmanager

            @contextmanager
            def _tx():
                yield self.conn

            return _tx()

    snapshot = DirectorySnapshot(
        especialidades=(),
        medicos=(),
        servicios=(),
        citas_medico=(),
        citas_lugar=((CITA, CONSULTORIO, CONSULTORIO_NOMBRE, SEDE, SEDE_NOMBRE),),
    )
    replace_directory(snapshot, _Target())

    place_writes = [params for sql, params in written if "consultorio_id" in sql]
    assert place_writes == [(CONSULTORIO, CONSULTORIO_NOMBRE, SEDE, SEDE_NOMBRE, CITA)]
