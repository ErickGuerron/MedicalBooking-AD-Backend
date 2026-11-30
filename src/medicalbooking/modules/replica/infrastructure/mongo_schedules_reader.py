"""Doctors' work hours from the MongoDB Atlas snapshot: the second source of the outage read.

Returns the same shape as the Supabase doctor_schedules query: the week in force per active
doctor on the day, with the doctor's name. The weeks come from horarios_trabajo (one document per
doctor and week, written by the catalog sync) and the names and the active flag from medicos
(the directory snapshot). The week rule is the one the Supabase path uses.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from medicalbooking.modules.replica.application.horarios_contingencia import vigente_por_medico
from medicalbooking.modules.replica.infrastructure.mongo_declared_hours import HORARIOS
from medicalbooking.modules.replica.infrastructure.mongo_directory import MEDICOS


class MongoScheduleReader:
    def __init__(self, database: Any) -> None:
        self._database = database

    def doctor_schedules(self, on: date) -> list[dict[str, Any]]:
        doctors = {
            doctor["_id"]: doctor
            for doctor in self._database[MEDICOS].find(
                {"activo": True}, {"nombre": 1, "apellido": 1}
            )
        }
        rows = []
        for week in self._database[HORARIOS].find({"vigente_desde": {"$lte": on.isoformat()}}):
            doctor = doctors.get(week["medico_id"])
            if doctor is None:
                continue
            rows.append(
                (
                    week["medico_id"],
                    doctor["nombre"],
                    doctor["apellido"],
                    date.fromisoformat(week["vigente_desde"]),
                    week["bloques"],
                )
            )
        return vigente_por_medico(rows, on=on)
