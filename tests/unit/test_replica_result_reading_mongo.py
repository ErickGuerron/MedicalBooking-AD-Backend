"""MongoDB projection of the laboratory's final reading (resultado_laboratorio.revisado).

The fake database implements only what the handler uses: _id lookups for the processed-event
marker, and the array-element update on ``resultados.id`` with the positional ``$`` operator.
"""

from __future__ import annotations

import copy
import uuid
from datetime import UTC, datetime
from typing import Any

from pymongo.errors import DuplicateKeyError

from medicalbooking.modules.replica.infrastructure.mongo_projection import MongoOutboxHandler
from medicalbooking.modules.synchronization.domain.events import OutboxEvent

ORDEN = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
DETALLE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
RESULTADO = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
OTRO_RESULTADO = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
CREATED = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


class FakeCollection:
    def __init__(self) -> None:
        self.docs: dict[Any, dict[str, Any]] = {}

    def find_one(self, condition, projection=None):
        doc = self.docs.get(condition.get("_id"))
        return None if doc is None else copy.deepcopy(doc)

    def insert_one(self, document) -> None:
        if document["_id"] in self.docs:
            raise DuplicateKeyError("E11000 duplicate key")
        self.docs[document["_id"]] = copy.deepcopy(document)

    def update_one(self, condition, update, upsert=False) -> None:
        wanted = condition["resultados.id"]
        newest_allowed = condition["_v"]["$lte"]
        for doc in self.docs.values():
            if doc.get("_v", 0) > newest_allowed:
                continue
            for item in doc.get("resultados", []):
                if item.get("id") == wanted:
                    for name, value in update["$set"].items():
                        item[name.removeprefix("resultados.$.")] = value
                    return


class FakeDatabase:
    def __init__(self) -> None:
        self._collections: dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        return self._collections.setdefault(name, FakeCollection())


def _revisado_event(version: int) -> OutboxEvent:
    return OutboxEvent(
        id=uuid.uuid4(),
        aggregate_type="orden_laboratorio",
        aggregate_id=uuid.UUID(ORDEN),
        event_type="resultado_laboratorio.revisado",
        aggregate_version=version,
        created_at=CREATED,
        payload={
            "resultado_id": RESULTADO,
            "interpretacion_final": "Hallazgo confirmado (sintetico).",
        },
    )


def test_revisado_sets_the_final_reading_on_its_result_only() -> None:
    database = FakeDatabase()
    database["resultados_laboratorio"].docs[DETALLE] = {
        "_id": DETALLE,
        "_v": 3,
        "resultados": [
            {"id": RESULTADO, "nombre_analito": "Hemoglobina", "interpretacion": None},
            {"id": OTRO_RESULTADO, "nombre_analito": "Glucosa", "interpretacion": None},
        ],
    }

    MongoOutboxHandler(database).handle(_revisado_event(4))

    resultados = database["resultados_laboratorio"].docs[DETALLE]["resultados"]
    assert resultados[0]["interpretacion"] == "Hallazgo confirmado (sintetico)."
    assert resultados[1]["interpretacion"] is None
