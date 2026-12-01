"""The read-only screens from the MongoDB Atlas snapshot: the second source of an outage read.

Used only when the Supabase replica cannot be reached. It returns the same rows as the Supabase
queries (supabase_reader), so the handlers build the same JSON from either source.

Where each part comes from, and what the snapshot does not hold:

* Catalog (servicios, especialidades, medicos): the directory sync (mongo_directory), the same
  snapshot the Supabase directory receives. Only active rows are returned, in the Supabase order.
  The order compares names without case or accents, the way the replica's collation does.
* Accounts (usuarios, pacientes): the outbox projection (mongo_projection). An account holds its
  estado and role ids; the role-permission catalog is not projected to MongoDB, so the
  own-results permission the Supabase rule checks cannot be checked here. A deleted account
  leaves a tombstone, so "deleted" and "never projected" are told apart.
* Appointments (citas): the outbox projection, with the doctor and the place set by the
  directory sync. ``inicio``/``fin`` are stored as the ISO text of the UTC slot window; they are
  returned as UTC datetimes, like the replica's timestamptz columns.

Ids are stored in lower case (mongo_projection.canonical_id), so lookups use the lower-case text.
"""

from __future__ import annotations

import unicodedata
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from medicalbooking.modules.replica.application.fallback_read import (
    AccessDenied,
    AccountNotActive,
)
from medicalbooking.modules.replica.infrastructure.mongo_directory import (
    CITAS,
    ESPECIALIDADES,
    MEDICOS,
    SERVICIOS,
)
from medicalbooking.modules.replica.infrastructure.mongo_projection import TOMBSTONES

USUARIOS = "usuarios"
PACIENTES = "pacientes"
ACTIVE = "ACTIVO"

_CITA_FIELDS = {
    "estado": 1,
    "inicio": 1,
    "fin": 1,
    "medico_id": 1,
    "consultorio_id": 1,
    "consultorio_nombre": 1,
    "sede_id": 1,
    "sede_nombre": 1,
}


class MongoFallbackReader:
    def __init__(self, database: Any) -> None:
        self._database = database

    # ---------- accounts ----------

    def account_active(self, usuario_id: UUID) -> bool | None:
        """True when the snapshot holds the account as ACTIVO, False when it holds it in another
        state or as deleted, None when it holds nothing about it (it cannot tell)."""
        key = _key(usuario_id)
        account = self._database[USUARIOS].find_one({"_id": key}, {"estado": 1})
        if account is None:
            if self._database[TOMBSTONES].find_one({"_id": key}, {"_id": 1}) is not None:
                return False
            return None
        estado = account.get("estado")
        if estado is None:
            return None
        return estado == ACTIVE

    def patient_for(self, usuario_id: UUID) -> UUID:
        """The patient of an account the snapshot holds as ACTIVO. Raises before any patient
        data is read: an account the snapshot cannot vouch for is never resolved."""
        if self.account_active(usuario_id) is not True:
            raise AccountNotActive("account not verified as active in the MongoDB snapshot")
        # Two profiles for one account would be ambiguous: personal data is not guessed at.
        patients = list(
            self._database[PACIENTES].find({"usuario_id": _key(usuario_id)}, {"_id": 1}, limit=2)
        )
        if len(patients) != 1:
            raise AccessDenied("no single patient belongs to the account in the MongoDB snapshot")
        return UUID(str(patients[0]["_id"]))

    # ---------- catalog ----------

    def services(self) -> list[tuple]:
        """Active services: (id, nombre, duracion_min, precio_base, moneda, especialidad_id,
        requiere_orden_medica), like the Supabase query."""
        documents = self._database[SERVICIOS].find(
            {"activo": True},
            {
                "nombre": 1,
                "duracion_min": 1,
                "precio_base": 1,
                "moneda": 1,
                "especialidad_id": 1,
                "requiere_orden_medica": 1,
            },
        )
        rows = [
            (
                d["_id"],
                d["nombre"],
                d["duracion_min"],
                d["precio_base"],
                d.get("moneda"),
                d.get("especialidad_id"),
                d.get("requiere_orden_medica", False),
            )
            for d in documents
        ]
        return sorted(rows, key=lambda row: (_collate(row[1]), row[1], str(row[0])))

    def specialties(self) -> list[tuple]:
        """Active specialties: (id, nombre)."""
        documents = self._database[ESPECIALIDADES].find({"activo": True}, {"nombre": 1})
        rows = [(d["_id"], d["nombre"]) for d in documents]
        return sorted(rows, key=lambda row: (_collate(row[1]), row[1], row[0]))

    def doctors(self) -> list[tuple]:
        """Active doctors: (id, nombre, apellido), by surname then name."""
        documents = self._database[MEDICOS].find({"activo": True}, {"nombre": 1, "apellido": 1})
        rows = [(d["_id"], d["nombre"], d["apellido"]) for d in documents]
        return sorted(
            rows,
            key=lambda row: (_collate(row[2]), _collate(row[1]), row[2], row[1], str(row[0])),
        )

    # ---------- own appointments ----------

    def appointments_of(
        self, patient_id: UUID, estado: str | None, limit: int, offset: int
    ) -> list[tuple]:
        """The patient's appointments, newest first, as the Supabase rows: (id, estado, inicio,
        fin, medico_id, nombre, apellido, consultorio_id, consultorio_nombre, sede_id,
        sede_nombre). Only documents of this patient are ever read."""
        query: dict[str, Any] = {"paciente_id": _key(patient_id)}
        if estado is not None:
            query["estado"] = estado
        citas = [
            cita
            for cita in self._database[CITAS].find(query, _CITA_FIELDS)
            # A slot window is required to show the appointment; one without it is not invented.
            if cita.get("inicio") is not None and cita.get("fin") is not None
        ]
        medico_ids = sorted({c["medico_id"] for c in citas if c.get("medico_id") is not None})
        doctors = {
            d["_id"]: d
            for d in self._database[MEDICOS].find(
                {"_id": {"$in": medico_ids}}, {"nombre": 1, "apellido": 1}
            )
        }
        # Same order as the Supabase query: inicio DESC, then id ASC (two stable sorts).
        citas.sort(key=lambda c: str(c["_id"]))
        citas.sort(key=lambda c: _utc(c["inicio"]), reverse=True)
        rows = []
        for cita in citas[offset : offset + limit]:
            doctor = doctors.get(cita.get("medico_id"), {})
            rows.append(
                (
                    cita["_id"],
                    cita.get("estado"),
                    _utc(cita["inicio"]),
                    _utc(cita["fin"]),
                    cita.get("medico_id"),
                    doctor.get("nombre"),
                    doctor.get("apellido"),
                    cita.get("consultorio_id"),
                    cita.get("consultorio_nombre"),
                    cita.get("sede_id"),
                    cita.get("sede_nombre"),
                )
            )
        return rows


def _key(value: UUID) -> str:
    return str(value).lower()


def _utc(value: Any) -> datetime:
    """The slot window as a UTC datetime. The projection stores the ISO text of inicio_utc (no
    offset); a BSON date comes back naive and is UTC too."""
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _collate(text: Any) -> str:
    """Sort key without case or accents, close to the replica's linguistic collation."""
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()
