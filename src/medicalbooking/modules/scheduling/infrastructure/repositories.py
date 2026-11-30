"""SQL Server adapter for the scheduling ports.

Each reservation and cancellation runs in one transaction: the conditional UPDATE on the
slot is the first guard, the filtered unique index is the second, and the history and
outbox rows commit with the appointment or not at all. Parameterized SQL only.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import Connection, Engine, bindparam, text
from sqlalchemy.exc import IntegrityError

from medicalbooking.modules.laboratory.application.ports import AuditEvent
from medicalbooking.modules.scheduling.application.ports import (
    Appointment,
    AppointmentSummary,
    ApprovalStatus,
    AvailableSlot,
    CancelCommand,
    CancelOutcome,
    CancelStatus,
    CloseConsultationCommand,
    Consultation,
    ConsultationOutcome,
    ConsultationStatus,
    Consultorio,
    ConsultorioDetail,
    ConsultorioOwned,
    DoctorProfile,
    MarkNoShowCommand,
    MarkSampleCommand,
    NoShowStatus,
    OpenConsultationCommand,
    ReserveCommand,
    ReserveOutcome,
    ReserveStatus,
    SampleStatus,
    SedeDetail,
)
from medicalbooking.modules.scheduling.domain.clinic_hours import (
    BRANCH_TZ,
    FRANJAS,
    SLOT_MINUTES,
    WorkBlock,
    confirmed_week_payload,
    declared_hours_payload,
    local_to_utc_naive,
    retired_week_payload,
)
from medicalbooking.modules.scheduling.domain.policies import (
    ACTIVE_BOOKING_STATES,
    ACTIVE_STATES,
    cancellation_window_closed,
    doctor_cancellation_blockers,
    month_bounds,
)
from medicalbooking.shared.infrastructure.outbox import append_outbox
from medicalbooking.shared.infrastructure.sql_errors import is_unique_violation, retry_on_deadlock

_BOOKED = "PENDIENTE_PAGO"
_CANCELLED = "CANCELADA"


def _as_guid(value: object) -> uuid.UUID | None:
    """The value as a UUID, or None when it is not one (so no SQL is sent for a malformed id)."""
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _coordinate(value: object) -> float | None:
    """A decimal(9,6) coordinate as a float, keeping a missing one missing."""
    return None if value is None else float(value)  # type: ignore[arg-type]


def _canonical(value: object) -> str:
    """SQL Server returns GUIDs in upper case; the API uses lower case. Normalize both ways."""
    return str(uuid.UUID(str(value)))


def _utc_naive(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)


def _utc_aware(moment: datetime | None) -> datetime | None:
    return None if moment is None else moment.replace(tzinfo=UTC)


def _appointment(row) -> Appointment:
    return Appointment(
        id=_canonical(row.id),
        key=row.clave_idempotencia,
        patient_user_id=_canonical(row.patient_user_id),
        horario_id=_canonical(row.horario_id),
        servicio_id=_canonical(row.servicio_id),
        estado=row.estado,
        motivo=row.motivo,
        expiracion_reserva=_utc_aware(row.expiracion_reserva),
    )


def _outbox(
    conn: Connection, appointment_id: str, event: str, payload: dict, now: datetime
) -> None:
    """Each event takes the next version of its appointment (the outbox is unique per version)."""
    append_outbox(conn, "cita", appointment_id, event, payload, now)


# Confirmed weeks are their own aggregate: the declared-hours snapshot reads medico_horario only.
WEEK_AGGREGATE = "medico_semana"


def append_confirmed_week_event(
    conn: Connection, medico_id: str, semana: date, now: datetime
) -> None:
    """Replica event: the doctor's whole week, every slot in it, read in the caller's transaction.

    The slots are read after the administrator generates them, so the event carries every slot of
    the week in any consultorio. The replica keeps the newest version of each week.
    """
    rows = conn.execute(
        text(
            "SELECT h.id, h.inicio_utc, h.fin_utc FROM horarios_disponibles AS h "
            "JOIN agendas AS a ON a.id = h.agenda_id "
            "WHERE a.medico_id = :m AND h.inicio_utc >= :lo AND h.inicio_utc < :hi "
            "ORDER BY h.inicio_utc"
        ),
        {
            "m": medico_id,
            "lo": local_to_utc_naive(semana, time(0)),
            "hi": local_to_utc_naive(semana + timedelta(days=7), time(0)),
        },
    ).all()
    append_outbox(
        conn,
        WEEK_AGGREGATE,
        _canonical(medico_id),
        "horario_semana.confirmada",
        confirmed_week_payload(
            medico_id,
            semana,
            now,
            [(row.id, _utc_aware(row.inicio_utc), _utc_aware(row.fin_utc)) for row in rows],
        ),
        now,
    )


def append_retired_week_event(
    conn: Connection, medico_id: str, semana: date, now: datetime
) -> None:
    """Replica event: the week is no longer confirmed, so the replica removes it."""
    append_outbox(
        conn,
        WEEK_AGGREGATE,
        _canonical(medico_id),
        "horario_semana.retirada",
        retired_week_payload(medico_id, semana),
        now,
    )


def emit_cita_snapshot(conn: Connection, cita_id: str, moment: datetime) -> None:
    """Replica snapshot of an appointment and its slot window, written with the change itself.

    The booking's free text, the idempotency key and the row version are never read here, so
    they can never leave SQL Server. The snapshot is read inside the caller's transaction, after
    the change.
    """
    row = conn.execute(
        text(
            "SELECT c.id, c.paciente_id, c.servicio_id, c.estado, c.reservada_en, "
            "c.confirmada_en, c.cancelada_en, c.motivo_cancelacion_codigo, "
            "c.motivo_cancelacion_texto, h.inicio_utc, h.fin_utc, "
            "COALESCE(a.medico_id, a.laboratorista_id) AS medico_id "
            "FROM citas AS c JOIN horarios_disponibles AS h ON h.id = c.horario_id "
            "JOIN agendas AS a ON a.id = h.agenda_id "
            "WHERE c.id = :c"
        ),
        {"c": cita_id},
    ).one()
    appointment_id = _canonical(row.id)
    append_outbox(
        conn,
        "cita",
        appointment_id,
        "cita.actualizada",
        {
            "cita": {
                "id": appointment_id,
                "paciente_id": _canonical(row.paciente_id),
                "servicio_id": _canonical(row.servicio_id),
                "medico_id": _canonical(row.medico_id),
                "estado": row.estado,
                "reservada_en": row.reservada_en.isoformat(),
                "confirmada_en": row.confirmada_en.isoformat() if row.confirmada_en else None,
                "cancelada_en": row.cancelada_en.isoformat() if row.cancelada_en else None,
                "motivo_cancelacion_codigo": row.motivo_cancelacion_codigo,
                "motivo_cancelacion_texto": row.motivo_cancelacion_texto,
                "inicio": row.inicio_utc.isoformat(),
                "fin": row.fin_utc.isoformat(),
            }
        },
        moment,
    )


def _history(
    conn: Connection,
    appointment_id: str,
    actor: str | None,
    before: str | None,
    after: str,
    now: datetime,
) -> None:
    conn.execute(
        text(
            "INSERT INTO historial_estados_cita (id, cita_id, usuario_id, estado_anterior, "
            "estado_nuevo, cambiado_en) VALUES (:id, :cita, :usuario, :antes, :despues, :ahora)"
        ),
        {
            "id": str(uuid.uuid4()),
            "cita": appointment_id,
            "usuario": actor,
            "antes": before,
            "despues": after,
            "ahora": now,
        },
    )


def confirm_appointment_of_invoice(
    conn: Connection, factura_id: str, moment: datetime, cutoff: timedelta = timedelta(0)
) -> bool:
    """Move the appointment of a paid invoice from PENDIENTE_PAGO to CONFIRMADA.

    Runs inside the caller's payment transaction: the state, ``confirmada_en``, the history row
    and the replica snapshot commit with the payment or not at all. A PENDIENTE_PAGO appointment
    moves to CONFIRMADA. An EXPIRADA one (the hold ended before the payment) is reactivated only
    when its slot is still free, see ``_reactivate_expired``. A cancelled appointment never moves.
    Returns False (and changes nothing)
    when the invoice has no appointment or it is already in another state; that never fails the
    payment confirmation. ``moment`` is naive UTC, like the payment timestamps.
    """
    cita_id = conn.execute(
        text("SELECT cita_id FROM facturas WHERE id = :f"), {"f": factura_id}
    ).scalar()
    if cita_id is None:
        return False
    moved = conn.execute(
        text(
            "UPDATE citas SET estado = 'CONFIRMADA', confirmada_en = :ahora "
            "WHERE id = :c AND estado = 'PENDIENTE_PAGO'"
        ),
        {"c": str(cita_id), "ahora": moment},
    ).rowcount
    if moved != 1:
        return _reactivate_expired(conn, cita_id, moment, cutoff)
    appointment_id = _canonical(cita_id)
    _history(conn, appointment_id, None, _BOOKED, "CONFIRMADA", moment)
    emit_cita_snapshot(conn, appointment_id, moment)
    return True


def _reactivate_expired(
    conn: Connection, cita_id: object, moment: datetime, cutoff: timedelta = timedelta(0)
) -> bool:
    """A payment that arrives after its hold ended reactivates the visit, if the slot is still free.

    Only an EXPIRADA appointment is reactivated, and only when its slot is DISPONIBLE and starts
    more than ``cutoff`` (the booking lead time) after ``moment``. The conditional claim of the
    slot is the same guard a booking uses, so a slot another patient took keeps its owner: then
    nothing changes and this returns False.
    """
    row = conn.execute(
        text("SELECT horario_id FROM citas WHERE id = :c AND estado = 'EXPIRADA'"),
        {"c": str(cita_id)},
    ).first()
    if row is None:
        return False
    claimed = conn.execute(
        text(
            "UPDATE horarios_disponibles SET estado = 'RESERVADO' "
            "WHERE id = :h AND estado = 'DISPONIBLE' AND inicio_utc > :limite"
        ),
        {"h": row.horario_id, "limite": moment + cutoff},
    ).rowcount
    if claimed != 1:
        return False
    appointment_id = _canonical(cita_id)
    conn.execute(
        text(
            "UPDATE citas SET estado = 'CONFIRMADA', confirmada_en = :ahora "
            "WHERE id = :c AND estado = 'EXPIRADA'"
        ),
        {"c": str(cita_id), "ahora": moment},
    )
    _history(conn, appointment_id, None, "EXPIRADA", "CONFIRMADA", moment)
    emit_cita_snapshot(conn, appointment_id, moment)
    return True


_LOCK_AGENDA_APPOINTMENT = text(
    "SELECT c.id, c.estado, c.paciente_id, h.agenda_id, a.medico_id "
    "FROM citas AS c WITH (UPDLOCK, ROWLOCK) "
    "JOIN horarios_disponibles h ON h.id = c.horario_id "
    "JOIN agendas a ON a.id = h.agenda_id LEFT JOIN medicos m ON m.id = a.medico_id "
    "WHERE c.id = :cita AND m.usuario_id = :usuario"
)


def lock_agenda_appointment(conn: Connection, cita_id: str, doctor_user_id: str):
    """Lock an appointment of the doctor's own agenda for the rest of the transaction.

    Returns the row (id, estado, paciente_id, agenda_id, medico_id), or None when the
    appointment does not exist or belongs to another doctor's agenda.
    """
    return conn.execute(
        _LOCK_AGENDA_APPOINTMENT, {"cita": cita_id, "usuario": doctor_user_id}
    ).first()


def ensure_consultation(conn: Connection, cita_id: str, now: datetime) -> tuple[str, bool]:
    """Return (consultation id, created) for an appointment, creating it when missing.

    One consultation per appointment (UNIQUE cita_id). The caller holds the appointment lock
    (``lock_agenda_appointment``), so two concurrent callers cannot both insert.
    """
    existing = conn.execute(
        text("SELECT id FROM consultas_medicas WHERE cita_id = :c"), {"c": cita_id}
    ).scalar()
    if existing is not None:
        return _canonical(existing), False
    consulta_id = str(uuid.uuid4())
    conn.execute(
        text(
            "INSERT INTO consultas_medicas (id, cita_id, inicio_atencion, motivo_consulta) "
            "SELECT :id, c.id, :ahora, c.motivo FROM citas c WHERE c.id = :c"
        ),
        {"id": consulta_id, "c": cita_id, "ahora": _utc_naive(now)},
    )
    return consulta_id, True


class SqlSchedulingStore:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    # ---------- doctor work hours and slot generation ----------

    def doctor_profile_for_user(self, user_id: str) -> DoctorProfile | None:
        return self._doctor_profile("usuario_id", user_id)

    def doctor_profile_by_id(self, medico_id: str) -> DoctorProfile | None:
        return self._doctor_profile("id", medico_id)

    def _doctor_profile(self, column: str, value: str) -> DoctorProfile | None:
        # `column` is a fixed name written in this module, never user input.
        if column == "id" and _as_guid(value) is None:
            return None
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    f"SELECT id, duracion_cita_min, activo FROM medicos WHERE {column} = :v"  # noqa: S608
                ),
                {"v": value},
            ).first()
        if row is None:
            return None
        return DoctorProfile(
            medico_id=_canonical(row.id),
            duracion_cita_min=row.duracion_cita_min,
            activo=bool(row.activo),
        )

    def get_work_blocks(self, medico_id: str, on: date) -> list[WorkBlock]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT b.dia_semana, b.inicio, b.fin "
                    "FROM horarios_trabajo_medico b "
                    "JOIN horarios_trabajo_version v ON v.id = b.version_id "
                    "WHERE v.medico_id = :m AND v.vigente_desde = ("
                    "SELECT MAX(v2.vigente_desde) FROM horarios_trabajo_version v2 "
                    "WHERE v2.medico_id = :m AND v2.vigente_desde <= :d) "
                    "ORDER BY b.dia_semana, b.inicio"
                ),
                {"m": medico_id, "d": on},
            ).all()
        return [
            WorkBlock(dia_semana=row.dia_semana, inicio=row.inicio, fin=row.fin) for row in rows
        ]

    def list_consultorios(self) -> list[Consultorio]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT c.id, c.nombre, s.nombre AS sede FROM consultorios c "
                    "JOIN sedes s ON s.id = c.sede_id WHERE c.activo = 1 AND s.activo = 1 "
                    "ORDER BY s.nombre, c.nombre"
                )
            ).all()
        return [
            Consultorio(id=_canonical(row.id), nombre=row.nombre, sede=row.sede) for row in rows
        ]

    # ---------- sedes and consultorios (administration) ----------

    def list_sedes(self) -> list[SedeDetail]:
        with self._engine.connect() as conn:
            sedes = conn.execute(
                text(
                    "SELECT id, nombre, direccion, activo, latitud, longitud "
                    "FROM sedes ORDER BY nombre"
                )
            ).all()
            offices = conn.execute(
                text("SELECT id, sede_id, nombre, activo FROM consultorios ORDER BY nombre")
            ).all()
        by_sede: dict[str, list[ConsultorioDetail]] = {}
        for office in offices:
            by_sede.setdefault(_canonical(office.sede_id), []).append(
                ConsultorioDetail(
                    id=_canonical(office.id), nombre=office.nombre, activo=bool(office.activo)
                )
            )
        return [
            SedeDetail(
                id=_canonical(row.id),
                nombre=row.nombre,
                direccion=row.direccion,
                activo=bool(row.activo),
                consultorios=tuple(by_sede.get(_canonical(row.id), [])),
                latitud=_coordinate(row.latitud),
                longitud=_coordinate(row.longitud),
            )
            for row in sedes
        ]

    def get_sede(self, sede_id: str) -> SedeDetail | None:
        guid = _as_guid(sede_id)
        if guid is None:
            return None
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT id, nombre, direccion, activo, latitud, longitud "
                    "FROM sedes WHERE id = :s"
                ),
                {"s": str(guid)},
            ).first()
            if row is None:
                return None
            offices = conn.execute(
                text(
                    "SELECT id, nombre, activo FROM consultorios WHERE sede_id = :s ORDER BY nombre"
                ),
                {"s": str(guid)},
            ).all()
        return SedeDetail(
            id=_canonical(row.id),
            nombre=row.nombre,
            direccion=row.direccion,
            activo=bool(row.activo),
            consultorios=tuple(
                ConsultorioDetail(id=_canonical(o.id), nombre=o.nombre, activo=bool(o.activo))
                for o in offices
            ),
            latitud=_coordinate(row.latitud),
            longitud=_coordinate(row.longitud),
        )

    def insert_sede(
        self,
        sede_id: str,
        nombre: str,
        direccion: str | None,
        latitud: float | None,
        longitud: float | None,
    ) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO sedes (id, nombre, direccion, latitud, longitud) "
                    "VALUES (:id, :n, :d, :lat, :lon)"
                ),
                {"id": sede_id, "n": nombre, "d": direccion, "lat": latitud, "lon": longitud},
            )

    def update_sede(
        self,
        sede_id: str,
        nombre: str,
        direccion: str | None,
        activo: bool,
        latitud: float | None,
        longitud: float | None,
    ) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE sedes SET nombre = :n, direccion = :d, activo = :a, "
                    "latitud = :lat, longitud = :lon WHERE id = :id"
                ),
                {
                    "id": sede_id,
                    "n": nombre,
                    "d": direccion,
                    "a": int(activo),
                    "lat": latitud,
                    "lon": longitud,
                },
            )

    def get_consultorio(self, consultorio_id: str) -> ConsultorioOwned | None:
        guid = _as_guid(consultorio_id)
        if guid is None:
            return None
        with self._engine.connect() as conn:
            row = conn.execute(
                text("SELECT id, sede_id, nombre, activo FROM consultorios WHERE id = :c"),
                {"c": str(guid)},
            ).first()
        if row is None:
            return None
        return ConsultorioOwned(
            id=_canonical(row.id),
            sede_id=_canonical(row.sede_id),
            nombre=row.nombre,
            activo=bool(row.activo),
        )

    def insert_consultorio(self, consultorio_id: str, sede_id: str, nombre: str) -> bool:
        try:
            with self._engine.begin() as conn:
                conn.execute(
                    text("INSERT INTO consultorios (id, sede_id, nombre) VALUES (:id, :s, :n)"),
                    {"id": consultorio_id, "s": sede_id, "n": nombre},
                )
        except IntegrityError as error:
            if not is_unique_violation(str(error.orig)):
                raise
            return False
        return True

    def update_consultorio(self, consultorio_id: str, nombre: str, activo: bool) -> bool:
        try:
            with self._engine.begin() as conn:
                conn.execute(
                    text("UPDATE consultorios SET nombre = :n, activo = :a WHERE id = :c"),
                    {"c": consultorio_id, "n": nombre, "a": int(activo)},
                )
        except IntegrityError as error:
            if not is_unique_violation(str(error.orig)):
                raise
            return False
        return True

    def has_future_bookings(self, consultorio_ids: list[str], now: datetime) -> bool:
        guids = [str(guid) for guid in (_as_guid(c) for c in consultorio_ids) if guid is not None]
        if not guids:
            return False
        statement = text(
            "SELECT TOP 1 1 FROM citas ct "
            "JOIN horarios_disponibles h ON h.id = ct.horario_id "
            "JOIN agendas a ON a.id = h.agenda_id "
            "WHERE a.consultorio_id IN :consultorios AND ct.estado IN :estados "
            "AND h.inicio_utc > :ahora"
        ).bindparams(
            bindparam("consultorios", expanding=True), bindparam("estados", expanding=True)
        )
        with self._engine.connect() as conn:
            found = conn.execute(
                statement,
                {
                    "consultorios": guids,
                    "estados": list(ACTIVE_BOOKING_STATES),
                    "ahora": _utc_naive(now),
                },
            ).first()
        return found is not None

    def declared_hours_exist(self, medico_id: str) -> bool:
        with self._engine.connect() as conn:
            found = conn.execute(
                text("SELECT 1 FROM horarios_trabajo_version WHERE medico_id = :m"),
                {"m": medico_id},
            ).first()
        return found is not None

    def week_confirmed(self, medico_id: str, semana: date) -> bool:
        with self._engine.connect() as conn:
            found = conn.execute(
                text(
                    "SELECT 1 FROM horarios_semana_confirmada WHERE medico_id = :m AND semana = :s"
                ),
                {"m": medico_id, "s": semana},
            ).first()
        return found is not None

    def confirm_week(self, medico_id: str, semana: date, now: datetime) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "IF NOT EXISTS (SELECT 1 FROM horarios_semana_confirmada "
                    "WHERE medico_id = :m AND semana = :s) "
                    "INSERT INTO horarios_semana_confirmada (medico_id, semana, confirmado_en) "
                    "VALUES (:m, :s, :ahora)"
                ),
                {"m": medico_id, "s": semana, "ahora": _utc_naive(now)},
            )
            append_confirmed_week_event(conn, medico_id, semana, now)

    def unconfirm_week(self, medico_id: str, semana: date, now: datetime) -> None:
        with self._engine.begin() as conn:
            removed = conn.execute(
                text("DELETE FROM horarios_semana_confirmada WHERE medico_id = :m AND semana = :s"),
                {"m": medico_id, "s": semana},
            ).rowcount
            if removed:
                append_retired_week_event(conn, medico_id, semana, now)

    def version_starts_on(self, medico_id: str, day: date) -> bool:
        with self._engine.connect() as conn:
            found = conn.execute(
                text(
                    "SELECT 1 FROM horarios_trabajo_version "
                    "WHERE medico_id = :m AND vigente_desde = :d"
                ),
                {"m": medico_id, "d": day},
            ).first()
        return found is not None

    def slot_starts_with_history(self, medico_id: str, since: datetime) -> set[datetime]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT DISTINCT h.inicio_utc FROM horarios_disponibles h "
                    "JOIN agendas a ON a.id = h.agenda_id "
                    "JOIN citas c ON c.horario_id = h.id "
                    "WHERE COALESCE(a.medico_id, a.laboratorista_id) = :m AND h.inicio_utc >= "
                    ":desde"
                ),
                {"m": medico_id, "desde": _utc_naive(since)},
            ).all()
        return {row.inicio_utc.replace(tzinfo=UTC) for row in rows}

    def delete_slots(self, medico_id: str, starts: list[datetime]) -> None:
        with self._engine.begin() as conn:
            for start in starts:
                conn.execute(
                    text(
                        "DELETE h FROM horarios_disponibles h "
                        "JOIN agendas a ON a.id = h.agenda_id "
                        "WHERE COALESCE(a.medico_id, a.laboratorista_id) = :m "
                        "AND h.inicio_utc = :s "
                        ""
                        ""
                        "AND NOT EXISTS (SELECT 1 FROM citas c WHERE c.horario_id = h.id)"
                    ),
                    {"m": medico_id, "s": _utc_naive(start)},
                )

    def replace_work_blocks(
        self, medico_id: str, blocks: list[WorkBlock], effective_from: date, now: datetime
    ) -> None:
        moment = _utc_naive(now)
        with self._engine.begin() as conn:
            version = conn.execute(
                text(
                    "SELECT id FROM horarios_trabajo_version "
                    "WHERE medico_id = :m AND vigente_desde = :d"
                ),
                {"m": medico_id, "d": effective_from},
            ).first()
            if version is None:
                version_id = str(uuid.uuid4())
                conn.execute(
                    text(
                        "INSERT INTO horarios_trabajo_version "
                        "(id, medico_id, vigente_desde, creado_en) "
                        "VALUES (:id, :m, :d, :ahora)"
                    ),
                    {"id": version_id, "m": medico_id, "d": effective_from, "ahora": moment},
                )
            else:
                version_id = str(version.id)
                conn.execute(
                    text("DELETE FROM horarios_trabajo_medico WHERE version_id = :v"),
                    {"v": version_id},
                )
            for block in blocks:
                conn.execute(
                    text(
                        "INSERT INTO horarios_trabajo_medico "
                        "(id, version_id, dia_semana, inicio, fin, actualizado_en) "
                        "VALUES (:id, :v, :d, :i, :f, :ahora)"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "v": version_id,
                        "d": block.dia_semana,
                        "i": block.inicio,
                        "f": block.fin,
                        "ahora": moment,
                    },
                )
            # A changed week is no longer confirmed: the administrator generates it again.
            removed = conn.execute(
                text("DELETE FROM horarios_semana_confirmada WHERE medico_id = :m AND semana = :d"),
                {"m": medico_id, "d": effective_from},
            ).rowcount
            if removed:
                append_retired_week_event(conn, medico_id, effective_from, moment)
            # Replica event (replica-work-hours S1): the whole week in the same transaction.
            append_outbox(
                conn,
                "medico_horario",
                _canonical(medico_id),
                "horario_trabajo.declarado",
                declared_hours_payload(_canonical(medico_id), effective_from, blocks),
                moment,
            )

    def consultorio_is_active(self, consultorio_id: str) -> bool:
        if _as_guid(consultorio_id) is None:
            return False
        with self._engine.connect() as conn:
            found = conn.execute(
                text("SELECT 1 FROM consultorios WHERE id = :c AND activo = 1"),
                {"c": consultorio_id},
            ).first()
        return found is not None

    def insert_generated_slots(
        self,
        medico_id: str,
        consultorio_id: str,
        desde: date,
        hasta: date,
        slots: list[tuple[datetime, datetime]],
    ) -> tuple[int, int]:
        return self._insert_slots("medico_id", medico_id, consultorio_id, desde, hasta, slots)

    def insert_laboratory_slots(
        self,
        laboratorista_id: str,
        consultorio_id: str,
        desde: date,
        hasta: date,
        slots: list[tuple[datetime, datetime]],
    ) -> tuple[int, int] | None:
        return self._insert_slots(
            "laboratorista_id", laboratorista_id, consultorio_id, desde, hasta, slots
        )

    def laboratory_starts_taken(
        self, laboratorista_id: str, starts: list[datetime]
    ) -> set[datetime]:
        with self._engine.connect() as conn:
            return _taken_by_another_laboratorist(conn, laboratorista_id, starts)

    def list_laboratorists(self) -> list[tuple[str, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT u.id, u.nombre, u.apellido FROM usuarios u "
                    "JOIN usuarios_roles ur ON ur.usuario_id = u.id "
                    "JOIN roles r ON r.id = ur.rol_id "
                    "WHERE r.nombre = 'LABORATORISTA' AND u.estado = 'ACTIVO' "
                    "ORDER BY u.nombre, u.apellido"
                )
            ).all()
        return [(_canonical(row.id), f"{row.nombre} {row.apellido}".strip()) for row in rows]

    def laboratorist_exists(self, usuario_id: str) -> bool:
        with self._engine.connect() as conn:
            found = conn.execute(
                text(
                    "SELECT 1 FROM usuarios_roles ur JOIN roles r ON r.id = ur.rol_id "
                    "WHERE ur.usuario_id = :u AND r.nombre = 'LABORATORISTA'"
                ),
                {"u": usuario_id},
            ).first()
        return found is not None

    def _insert_slots(
        self,
        owner_column: str,
        owner_id: str,
        consultorio_id: str,
        desde: date,
        hasta: date,
        slots: list[tuple[datetime, datetime]],
    ) -> tuple[int, int] | None:
        # owner_column is one of two names written in this module, never user input.
        owner = "COALESCE({c}.medico_id, {c}.laboratorista_id)"
        with self._engine.begin() as conn:
            if owner_column == "laboratorista_id":
                # One laboratory generation at a time, so two cannot both see a slot as free.
                conn.execute(
                    text(
                        "EXEC sp_getapplock @Resource = 'horarios_laboratorio', "
                        "@LockMode = 'Exclusive', @LockOwner = 'Transaction'"
                    )
                )
                starts = [start for start, _ in slots]
                if _taken_by_another_laboratorist(conn, owner_id, starts):
                    return None
            if slots:
                # Free slots longer than the grid step are replaced by the grid. Slots that have an
                # appointment record are kept as they are.
                conn.execute(
                    text(  # noqa: S608
                        "DELETE x FROM horarios_disponibles x "  # noqa: S608
                        "JOIN agendas a ON a.id = x.agenda_id "
                        f"WHERE {owner.format(c='a')} = :m AND x.estado = 'DISPONIBLE' "  # noqa: S608
                        "AND x.inicio_utc >= :lo AND x.fin_utc <= :hi "
                        "AND DATEDIFF(minute, x.inicio_utc, x.fin_utc) > :paso "
                        "AND NOT EXISTS (SELECT 1 FROM citas c WHERE c.horario_id = x.id)"
                    ),
                    {
                        "m": owner_id,
                        "lo": _utc_naive(min(start for start, _ in slots)),
                        "hi": _utc_naive(max(end for _, end in slots)),
                        "paso": SLOT_MINUTES,
                    },
                )
            agenda = conn.execute(
                text(
                    f"SELECT TOP 1 id FROM agendas WHERE {owner_column} = :m "  # noqa: S608
                    "AND consultorio_id = :c AND activa = 1 AND fecha_inicio <= :d "
                    "AND (fecha_fin IS NULL OR fecha_fin >= :h)"
                ),
                {"m": owner_id, "c": consultorio_id, "d": desde, "h": hasta},
            ).first()
            agenda_id = str(agenda.id) if agenda else str(uuid.uuid4())
            if agenda is None:
                conn.execute(
                    text(
                        f"INSERT INTO agendas (id, {owner_column}, consultorio_id, "  # noqa: S608
                        "fecha_inicio, fecha_fin, activa) VALUES (:id, :m, :c, :d, :h, 1)"
                    ),
                    {"id": agenda_id, "m": owner_id, "c": consultorio_id, "d": desde, "h": hasta},
                )
            created = 0
            for start, end in slots:
                # An owner never has two slots at the same start, in any agenda.
                created += conn.execute(
                    text(  # noqa: S608
                        "INSERT INTO horarios_disponibles (id, agenda_id, inicio_utc, fin_utc) "  # noqa: S608
                        "SELECT :id, :a, :s, :e WHERE NOT EXISTS ("
                        "SELECT 1 FROM horarios_disponibles h "
                        "JOIN agendas ag ON ag.id = h.agenda_id "
                        f"WHERE {owner.format(c='ag')} = :m AND h.inicio_utc = :s)"  # noqa: S608
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "a": agenda_id,
                        "s": _utc_naive(start),
                        "e": _utc_naive(end),
                        "m": owner_id,
                    },
                ).rowcount
        return created, len(slots) - created

    def service_franja(self, servicio_id: str) -> str | None:
        if _as_guid(servicio_id) is None:
            return None
        with self._engine.connect() as conn:
            row = conn.execute(
                text("SELECT franja FROM servicios_medicos WHERE id = :s"), {"s": servicio_id}
            ).first()
        return row.franja if row else None

    def service_duration(self, servicio_id: str) -> int | None:
        if _as_guid(servicio_id) is None:
            return None
        with self._engine.connect() as conn:
            return conn.execute(
                text("SELECT duracion_min FROM servicios_medicos WHERE id = :s"), {"s": servicio_id}
            ).scalar()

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
    ) -> list[AvailableSlot]:
        # A slot still held by a pending appointment whose hold ended is free as well: booking it
        # releases that hold first (see _reserve_once), so the patient never waits for the sweep.
        free = "h.estado = 'DISPONIBLE'"
        if now is not None:
            free = (
                "(h.estado = 'DISPONIBLE' OR (h.estado = 'RESERVADO' AND EXISTS ("
                "SELECT 1 FROM citas c WHERE c.horario_id = h.id AND c.estado = 'PENDIENTE_PAGO' "
                "AND c.expiracion_reserva <= :ahora)))"
            )
        sql = (
            "SELECT TOP (:limite) h.id, COALESCE(m.id, a.laboratorista_id) AS medico_id, "
            "h.inicio_utc, h.fin_utc, "
            "u.nombre, u.apellido, "
            "co.id AS consultorio_id, co.nombre AS consultorio_nombre, "
            "s.id AS sede_id, s.nombre AS sede_nombre "
            "FROM horarios_disponibles h "
            "JOIN agendas a ON a.id = h.agenda_id "
            "JOIN consultorios co ON co.id = a.consultorio_id "
            "JOIN sedes s ON s.id = co.sede_id "
            "LEFT JOIN medicos m ON m.id = a.medico_id "
            "JOIN usuarios u ON u.id = COALESCE(m.usuario_id, a.laboratorista_id) "
            "WHERE "
        )
        sql += free
        sql += " AND a.activa = 1 AND (m.activo = 1 OR m.id IS NULL) "
        sql += "AND h.inicio_utc >= :inicio AND h.inicio_utc < :fin "
        params: dict[str, object] = {
            "limite": limit,
            "inicio": _utc_naive(start),
            "fin": _utc_naive(end),
        }
        if now is not None:
            params["ahora"] = _utc_naive(now)
        if medico_id is not None:
            sql += "AND m.id = :medico "
            params["medico"] = str(medico_id)
        if especialidad_id is not None:
            sql += (
                "AND EXISTS (SELECT 1 FROM medicos_especialidades me WHERE me.medico_id = m.id "
                "AND me.especialidad_id = :esp) "
            )
            params["esp"] = especialidad_id
        if sede_id is not None:
            sql += "AND s.id = :sede "
            params["sede"] = str(sede_id)
        if franja is not None:
            # Branch time is UTC-5, as the slot generation uses.
            local = "CAST(DATEADD(hour, -5, h.inicio_utc) AS time)"
            sql += f"AND {local} >= :franja_ini AND {local} < :franja_fin "
            params["franja_ini"], params["franja_fin"] = FRANJAS[franja]
        if duracion_min is not None:
            # The service is free for its whole duration: no other slot overlaps it, and the grid
            # covers its last grid step. Expired holds on other slots are freed by the sweep.
            sql += (
                "AND NOT EXISTS (SELECT 1 FROM horarios_disponibles x "
                "JOIN agendas ax ON ax.id = x.agenda_id "
                "WHERE COALESCE(ax.medico_id, ax.laboratorista_id) = COALESCE(a.medico_id, "
                "a.laboratorista_id) "
                "AND x.id <> h.id AND x.estado <> 'DISPONIBLE' "
                "AND x.inicio_utc < DATEADD(minute, :dur, h.inicio_utc) "
                "AND x.fin_utc > h.inicio_utc) "
                "AND EXISTS (SELECT 1 FROM horarios_disponibles y "
                "JOIN agendas ay ON ay.id = y.agenda_id "
                "WHERE COALESCE(ay.medico_id, ay.laboratorista_id) = COALESCE(a.medico_id, "
                "a.laboratorista_id) "
                "AND y.inicio_utc < DATEADD(minute, :dur, h.inicio_utc) "
                "AND y.fin_utc >= DATEADD(minute, :dur, h.inicio_utc)) "
            )
            params["dur"] = int(duracion_min)
        sql += "ORDER BY h.inicio_utc"
        with self._engine.connect() as conn:
            rows = conn.execute(text(sql), params).all()
        return [
            AvailableSlot(
                horario_id=_canonical(row.id),
                medico_id=_canonical(row.medico_id),
                inicio_utc=_utc_aware(row.inicio_utc),
                fin_utc=_utc_aware(row.fin_utc),
                medico_nombre=f"{row.nombre} {row.apellido}".strip(),
                consultorio_id=_canonical(row.consultorio_id),
                consultorio_nombre=row.consultorio_nombre,
                sede_id=_canonical(row.sede_id),
                sede_nombre=row.sede_nombre,
            )
            for row in rows
        ]

    def find_slot(self, horario_id: str) -> datetime | None:
        with self._engine.connect() as conn:
            start = conn.execute(
                text("SELECT inicio_utc FROM horarios_disponibles WHERE id = :h"),
                {"h": horario_id},
            ).scalar()
        return _utc_aware(start)

    def service_is_active(self, servicio_id: str) -> bool:
        with self._engine.connect() as conn:
            found = conn.execute(
                text("SELECT 1 FROM servicios_medicos WHERE id = :s AND activo = 1"),
                {"s": servicio_id},
            ).first()
        return found is not None

    def find_appointment_by_key(self, key: str) -> Appointment | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                text(_APPOINTMENT_SELECT + "WHERE c.clave_idempotencia = :k"), {"k": key}
            ).first()
        return None if row is None else _appointment(row)

    def late_cancellations_since(
        self, patient_user_id: str, *, since: datetime, notice_hours: int
    ) -> int:
        with self._engine.connect() as conn:
            count = conn.execute(
                text(
                    "SELECT COUNT(*) FROM citas c "
                    "JOIN pacientes p ON p.id = c.paciente_id "
                    "JOIN horarios_disponibles h ON h.id = c.horario_id "
                    "WHERE p.usuario_id = :u AND c.estado = 'CANCELADA' "
                    "AND c.cancelada_en >= :desde "
                    "AND DATEDIFF(MINUTE, c.cancelada_en, h.inicio_utc) < :minutos"
                ),
                {"u": patient_user_id, "desde": _utc_naive(since), "minutos": notice_hours * 60},
            ).scalar()
        return int(count or 0)

    def has_doctor_profile(self, user_id: str) -> bool:
        with self._engine.connect() as conn:
            found = conn.execute(
                text("SELECT 1 FROM medicos WHERE usuario_id = :u"), {"u": user_id}
            ).first()
        return found is not None

    def list_patient_appointments(self, patient_user_id, estado, limit, offset):
        return self._list_summaries(
            _PATIENT_SOURCE, patient_user_id, estado, limit, offset, with_medico=True
        )

    def list_laboratory_appointments(self, user_id, estado, limit, offset):
        return self._list_summaries(
            _LABORATORY_SOURCE, user_id, estado, limit, offset, with_patient=True
        )

    def list_agenda_appointments(self, doctor_user_id, estado, limit, offset):
        return self._list_summaries(
            _AGENDA_SOURCE, doctor_user_id, estado, limit, offset, with_patient=True
        )

    def list_cancellation_candidates(
        self,
        estado: str | None,
        limit: int,
        offset: int,
        medico_registro: str | None = None,
    ) -> list[AppointmentSummary]:
        """Doctor identity only: no patient and no doctor phone are selected."""
        sql = _CANDIDATE_SELECT + _CANDIDATE_SOURCE
        params: dict[str, object] = {
            "saltar": offset,
            "cantidad": limit,
        }
        if estado is not None:
            sql += "AND c.estado = :estado "
            params["estado"] = estado
        if medico_registro:
            sql += "AND m.registro_profesional = :reg "
            params["reg"] = medico_registro
        sql += "ORDER BY h.inicio_utc, c.id OFFSET :saltar ROWS FETCH NEXT :cantidad ROWS ONLY"
        with self._engine.connect() as conn:
            rows = conn.execute(text(sql), params).all()
        return [
            AppointmentSummary(
                id=_canonical(row.id),
                estado=row.estado,
                inicio_utc=_utc_aware(row.inicio_utc),
                fin_utc=_utc_aware(row.fin_utc),
                medico_id=_canonical(row.medico_id),
                medico_nombre=f"{row.medico_nombre} {row.medico_apellido}".strip(),
                medico_registro=row.medico_registro,
                tiene_aprobacion=bool(row.tiene_aprobacion),
            )
            for row in rows
        ]

    def record_audit(self, event: AuditEvent) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO auditoria_accesos (id, usuario_id, paciente_id, entidad, "
                    "entidad_id, accion, fecha_evento, resultado) "
                    "VALUES (:id, :u, :p, :entidad, :entidad_id, :accion, :ahora, :resultado)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "u": event.actor_user_id,
                    "p": event.paciente_id,
                    "entidad": event.entidad,
                    "entidad_id": event.entidad_id,
                    "accion": event.accion,
                    "ahora": _utc_naive(event.occurred_at),
                    "resultado": event.resultado,
                },
            )

    def _list_summaries(
        self, source: str, user_id, estado, limit, offset, with_patient=False, with_medico=False
    ):
        """A patient's listing carries the doctor of each row (contact data); the doctor's agenda
        adds the patient. Nothing else is selected."""
        if with_patient:
            select = _AGENDA_SUMMARY_SELECT
        elif with_medico:
            select = _PATIENT_SUMMARY_SELECT
        else:
            select = _SUMMARY_SELECT
        sql = select + source
        params: dict[str, object] = {
            "usuario": str(user_id),
            "saltar": offset,
            "cantidad": limit,
        }
        if estado is not None:
            sql += "AND c.estado = :estado "
            params["estado"] = estado
        sql += "ORDER BY h.inicio_utc, c.id OFFSET :saltar ROWS FETCH NEXT :cantidad ROWS ONLY"
        with self._engine.connect() as conn:
            rows = conn.execute(text(sql), params).all()
        return [
            AppointmentSummary(
                id=_canonical(row.id),
                estado=row.estado,
                inicio_utc=_utc_aware(row.inicio_utc),
                fin_utc=_utc_aware(row.fin_utc),
                **(
                    {
                        "paciente_id": _canonical(row.paciente_id),
                        "paciente_nombre": f"{row.paciente_nombre} {row.paciente_apellido}".strip(),
                    }
                    if with_patient
                    else {}
                ),
                **(
                    {
                        "medico_id": _canonical(row.medico_id),
                        "medico_nombre": f"{row.medico_nombre} {row.medico_apellido}".strip(),
                        "medico_registro": row.medico_registro,
                        "medico_telefono": row.medico_telefono,
                    }
                    if with_medico
                    else {}
                ),
                pago_id=_canonical(row._mapping["pago_id"])
                if row._mapping.get("pago_id")
                else None,
                reembolso_estado=row._mapping.get("reembolso_estado"),
                consultorio_id=_canonical(row._mapping["consultorio_id"])
                if row._mapping.get("consultorio_id")
                else None,
                consultorio_nombre=row._mapping.get("consultorio_nombre"),
                sede_id=_canonical(row._mapping["sede_id"])
                if row._mapping.get("sede_id")
                else None,
                sede_nombre=row._mapping.get("sede_nombre"),
            )
            for row in rows
        ]

    def open_consultation(self, command: OpenConsultationCommand) -> ConsultationOutcome:
        return retry_on_deadlock(lambda: self._open_consultation_once(command))

    def _open_consultation_once(self, command: OpenConsultationCommand) -> ConsultationOutcome:
        with self._engine.begin() as conn:
            cita = lock_agenda_appointment(conn, command.appointment_id, command.actor_user_id)
            if cita is None:
                return ConsultationOutcome(ConsultationStatus.NOT_FOUND_OR_FORBIDDEN, None)
            if cita.estado not in command.allowed_states:
                return ConsultationOutcome(ConsultationStatus.STATE_NOT_ALLOWED, None)
            consulta_id, created = ensure_consultation(conn, str(cita.id), command.now)
            if created:
                conn.execute(
                    text(
                        "INSERT INTO auditoria_accesos (id, usuario_id, paciente_id, entidad, "
                        "entidad_id, accion, fecha_evento, resultado) "
                        "VALUES (:id, :u, :p, 'consulta_medica', :e, 'abrir', :ahora, 'OK')"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "u": command.actor_user_id,
                        "p": str(cita.paciente_id),
                        "e": consulta_id,
                        "ahora": _utc_naive(command.now),
                    },
                )
            row = conn.execute(
                text(
                    "SELECT id, cita_id, estado, inicio_atencion, motivo_consulta "
                    "FROM consultas_medicas WHERE id = :id"
                ),
                {"id": consulta_id},
            ).one()
        status = ConsultationStatus.CREATED if created else ConsultationStatus.EXISTING
        return ConsultationOutcome(
            status,
            Consultation(
                id=_canonical(row.id),
                cita_id=_canonical(row.cita_id),
                estado=row.estado,
                inicio_atencion=_utc_aware(row.inicio_atencion),
                motivo_consulta=row.motivo_consulta,
            ),
        )

    def mark_no_show(self, command: MarkNoShowCommand) -> NoShowStatus:
        return retry_on_deadlock(lambda: self._mark_no_show_once(command))

    def _mark_no_show_once(self, command: MarkNoShowCommand) -> NoShowStatus:
        with self._engine.begin() as conn:
            cita = lock_agenda_appointment(conn, command.appointment_id, command.actor_user_id)
            if cita is None:
                return NoShowStatus.NOT_FOUND_OR_FORBIDDEN
            if cita.estado not in command.allowed_states:
                return NoShowStatus.STATE_NOT_ALLOWED
            inicio = conn.execute(
                text(
                    "SELECT h.inicio_utc FROM citas c "
                    "JOIN horarios_disponibles h ON h.id = c.horario_id WHERE c.id = :c"
                ),
                {"c": str(cita.id)},
            ).scalar_one()
            ahora = _utc_naive(command.now)
            if ahora < inicio:
                return NoShowStatus.NOT_STARTED
            conn.execute(
                text("UPDATE citas SET estado = 'NO_ASISTIO' WHERE id = :c"), {"c": str(cita.id)}
            )
            _history(conn, str(cita.id), command.actor_user_id, cita.estado, "NO_ASISTIO", ahora)
            conn.execute(
                text(
                    "INSERT INTO auditoria_accesos (id, usuario_id, paciente_id, entidad, "
                    "entidad_id, accion, fecha_evento, resultado) "
                    "VALUES (:id, :u, :p, 'cita', :e, 'marcar_no_asistio', :ahora, 'OK')"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "u": command.actor_user_id,
                    "p": str(cita.paciente_id),
                    "e": str(cita.id),
                    "ahora": ahora,
                },
            )
        return NoShowStatus.MARKED

    def mark_sample_outcome(self, command: MarkSampleCommand) -> SampleStatus:
        with self._engine.begin() as conn:
            cita = conn.execute(
                text(
                    "SELECT c.id, c.estado, c.paciente_id, h.inicio_utc FROM citas c "
                    "WITH (UPDLOCK, ROWLOCK) JOIN horarios_disponibles h ON h.id = c.horario_id "
                    "JOIN agendas a ON a.id = h.agenda_id "
                    "WHERE c.id = :c AND a.laboratorista_id = :u"
                ),
                {"c": command.appointment_id, "u": command.actor_user_id},
            ).first()
            if cita is None:
                return SampleStatus.NOT_FOUND_OR_FORBIDDEN
            if cita.estado != "CONFIRMADA":
                return SampleStatus.STATE_NOT_ALLOWED
            ahora = _utc_naive(command.now)
            if ahora < cita.inicio_utc:
                return SampleStatus.NOT_STARTED
            slot_day = cita.inicio_utc.replace(tzinfo=UTC).astimezone(BRANCH_TZ).date()
            if slot_day != command.now.astimezone(BRANCH_TZ).date():
                return SampleStatus.NOT_TODAY
            nuevo = "COMPLETADA" if command.asistio else "NO_ASISTIO"
            conn.execute(
                text("UPDATE citas SET estado = :n WHERE id = :c AND estado = 'CONFIRMADA'"),
                {"n": nuevo, "c": str(cita.id)},
            )
            _history(conn, str(cita.id), command.actor_user_id, cita.estado, nuevo, ahora)
            conn.execute(
                text(
                    "INSERT INTO auditoria_accesos (id, usuario_id, paciente_id, entidad, "
                    "entidad_id, accion, fecha_evento, resultado) "
                    "VALUES (:id, :u, :p, 'cita', :e, :accion, :ahora, 'OK')"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "u": command.actor_user_id,
                    "p": str(cita.paciente_id),
                    "e": str(cita.id),
                    "accion": "marcar_muestra_asistio"
                    if command.asistio
                    else "marcar_muestra_no_asistio",
                    "ahora": ahora,
                },
            )
        return SampleStatus.MARKED

    def close_consultation(self, command: CloseConsultationCommand) -> ConsultationOutcome:
        return retry_on_deadlock(lambda: self._close_consultation_once(command))

    def _close_consultation_once(self, command: CloseConsultationCommand) -> ConsultationOutcome:
        with self._engine.begin() as conn:
            cita = lock_agenda_appointment(conn, command.appointment_id, command.actor_user_id)
            if cita is None:
                return ConsultationOutcome(ConsultationStatus.NOT_FOUND_OR_FORBIDDEN, None)
            if cita.estado not in command.allowed_states:
                return ConsultationOutcome(ConsultationStatus.STATE_NOT_ALLOWED, None)
            consulta_id, _ = ensure_consultation(conn, str(cita.id), command.now)
            estado = conn.execute(
                text("SELECT estado FROM consultas_medicas WHERE id = :id"), {"id": consulta_id}
            ).scalar()
            if estado == "CERRADA":
                return ConsultationOutcome(ConsultationStatus.ALREADY_CLOSED, None)
            conn.execute(
                text(
                    "UPDATE consultas_medicas SET observaciones = :o, plan_tratamiento = :p, "
                    "fin_atencion = :ahora, estado = 'CERRADA' WHERE id = :id"
                ),
                {
                    "o": command.observaciones,
                    "p": command.plan_tratamiento,
                    "ahora": _utc_naive(command.now),
                    "id": consulta_id,
                },
            )
            # The attention is done: the appointment moves to COMPLETADA (the consultation
            # states already accept it, so labs and a repeat open keep working).
            conn.execute(
                text("UPDATE citas SET estado = 'COMPLETADA' WHERE id = :c"),
                {"c": str(cita.id)},
            )
            conn.execute(
                text(
                    "INSERT INTO auditoria_accesos (id, usuario_id, paciente_id, entidad, "
                    "entidad_id, accion, fecha_evento, resultado) "
                    "VALUES (:id, :u, :p, 'consulta_medica', :e, 'cerrar', :ahora, 'OK')"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "u": command.actor_user_id,
                    "p": str(cita.paciente_id),
                    "e": consulta_id,
                    "ahora": _utc_naive(command.now),
                },
            )
            row = conn.execute(
                text(
                    "SELECT id, cita_id, estado, inicio_atencion, motivo_consulta, observaciones, "
                    "plan_tratamiento, fin_atencion FROM consultas_medicas WHERE id = :id"
                ),
                {"id": consulta_id},
            ).one()
        return ConsultationOutcome(
            ConsultationStatus.CLOSED,
            Consultation(
                id=_canonical(row.id),
                cita_id=_canonical(row.cita_id),
                estado=row.estado,
                inicio_atencion=_utc_aware(row.inicio_atencion),
                motivo_consulta=row.motivo_consulta,
                observaciones=row.observaciones,
                plan_tratamiento=row.plan_tratamiento,
                fin_atencion=_utc_aware(row.fin_atencion),
            ),
        )

    def reserve(self, command: ReserveCommand) -> ReserveOutcome:
        return retry_on_deadlock(lambda: self._reserve_once(command))

    def _reserve_once(self, command: ReserveCommand) -> ReserveOutcome:
        appointment_id = str(uuid.uuid4())
        try:
            with self._engine.begin() as conn:
                patient = conn.execute(
                    text("SELECT id FROM pacientes WHERE usuario_id = :u"),
                    {"u": command.patient_user_id},
                ).scalar()
                if patient is None:
                    return ReserveOutcome(ReserveStatus.NO_PATIENT_PROFILE, None)
                _release_expired_hold(conn, command.horario_id, _utc_naive(command.now))
                if not _claim_slots(
                    conn, command.horario_id, command.servicio_id, _utc_naive(command.now)
                ):
                    return ReserveOutcome(ReserveStatus.SLOT_UNAVAILABLE, None)
                conn.execute(
                    text(
                        "INSERT INTO citas (id, paciente_id, horario_id, servicio_id, estado, "
                        "motivo, "
                        "reservada_en, expiracion_reserva, clave_idempotencia) "
                        "VALUES (:id, :p, :h, :s, :estado, :motivo, :ahora, :expira, :clave)"
                    ),
                    {
                        "id": appointment_id,
                        "p": patient,
                        "h": command.horario_id,
                        "s": command.servicio_id,
                        "estado": _BOOKED,
                        "motivo": command.motivo,
                        "ahora": _utc_naive(command.now),
                        "expira": _utc_naive(command.hold_until),
                        "clave": command.key,
                    },
                )
                _history(
                    conn,
                    appointment_id,
                    command.patient_user_id,
                    None,
                    _BOOKED,
                    _utc_naive(command.now),
                )
                _outbox(
                    conn,
                    appointment_id,
                    "cita.reservada",
                    {
                        "cita_id": appointment_id,
                        "horario_id": command.horario_id,
                        "estado": _BOOKED,
                    },
                    _utc_naive(command.now),
                )
                emit_cita_snapshot(conn, appointment_id, _utc_naive(command.now))
        except IntegrityError as error:
            # Only a unique conflict (the active-slot index or the idempotency key lost a
            # race) is an expected answer. The transaction was rolled back: nothing was
            # reserved. Any other integrity failure is a defect and must surface as an error.
            if not is_unique_violation(str(error.orig)):
                raise
            return ReserveOutcome(ReserveStatus.SLOT_UNAVAILABLE, None)
        appointment = Appointment(
            id=appointment_id,
            key=command.key,
            patient_user_id=_canonical(command.patient_user_id),
            horario_id=_canonical(command.horario_id),
            servicio_id=_canonical(command.servicio_id),
            estado=_BOOKED,
            motivo=command.motivo,
            expiracion_reserva=command.hold_until,
        )
        return ReserveOutcome(ReserveStatus.CREATED, appointment)

    def cancel(self, command: CancelCommand) -> CancelOutcome:
        return retry_on_deadlock(lambda: self._cancel_once(command))

    def _cancel_once(self, command: CancelCommand) -> CancelOutcome:
        now = _utc_naive(command.now)
        with self._engine.begin() as conn:
            row = conn.execute(
                text(
                    "SELECT c.id, c.horario_id, c.servicio_id, c.estado, c.motivo, "
                    "c.clave_idempotencia, c.expiracion_reserva, p.usuario_id AS patient_user_id, "
                    "h.inicio_utc "
                    "FROM citas c WITH (UPDLOCK, ROWLOCK) "
                    "JOIN pacientes p ON p.id = c.paciente_id "
                    "JOIN horarios_disponibles h ON h.id = c.horario_id WHERE c.id = :id"
                ),
                {"id": command.appointment_id},
            ).first()
            if row is None or not _may_cancel(conn, command, row):
                return CancelOutcome(CancelStatus.NOT_FOUND_OR_FORBIDDEN, None)
            if row.estado not in ACTIVE_STATES:
                return CancelOutcome(CancelStatus.NOT_CANCELLABLE, None)
            if cancellation_window_closed(row.inicio_utc, now):
                return CancelOutcome(CancelStatus.WINDOW_CLOSED, None)
            if command.as_medico:
                blockers = _doctor_blockers(conn, command, row.id)
                if blockers:
                    return CancelOutcome(CancelStatus.REQUIRES_APPROVAL, None, blockers)
            updated = conn.execute(
                text(
                    "UPDATE citas SET estado = :nuevo, cancelada_en = :ahora, "
                    "motivo_cancelacion_codigo = :codigo, motivo_cancelacion_texto = :texto "
                    "WHERE id = :id AND estado IN ('PENDIENTE_PAGO', 'CONFIRMADA')"
                ),
                {
                    "nuevo": _CANCELLED,
                    "ahora": now,
                    "codigo": command.motivo_codigo,
                    "texto": command.motivo_texto,
                    "id": command.appointment_id,
                },
            ).rowcount
            if updated != 1:
                return CancelOutcome(CancelStatus.NOT_CANCELLABLE, None)
            _free_appointment_slots(conn, command.appointment_id)
            _history(
                conn, command.appointment_id, command.actor_user_id, row.estado, _CANCELLED, now
            )
            _outbox(
                conn,
                command.appointment_id,
                "cita.cancelada",
                {
                    "cita_id": command.appointment_id,
                    "horario_id": _canonical(row.horario_id),
                    "estado": _CANCELLED,
                },
                now,
            )
            emit_cita_snapshot(conn, command.appointment_id, now)
        return CancelOutcome(
            CancelStatus.CANCELLED,
            Appointment(
                id=_canonical(row.id),
                key=row.clave_idempotencia,
                patient_user_id=_canonical(row.patient_user_id),
                horario_id=_canonical(row.horario_id),
                servicio_id=_canonical(row.servicio_id),
                estado=_CANCELLED,
                motivo=row.motivo,
                expiracion_reserva=_utc_aware(row.expiracion_reserva),
            ),
        )

    def approve_doctor_cancellation(
        self, appointment_id: str, approver_user_id: str, motivo: str, now: datetime
    ) -> ApprovalStatus:
        """Record one admin approval for an appointment. The unique index on the appointment is
        the last guard against two admins approving at the same time."""
        moment = _utc_naive(now)
        try:
            with self._engine.begin() as conn:
                row = conn.execute(
                    text(
                        "SELECT c.estado, h.inicio_utc FROM citas c WITH (UPDLOCK, ROWLOCK) "
                        "JOIN horarios_disponibles h ON h.id = c.horario_id WHERE c.id = :id"
                    ),
                    {"id": appointment_id},
                ).first()
                if row is None:
                    return ApprovalStatus.NOT_FOUND
                if row.estado not in ACTIVE_STATES:
                    return ApprovalStatus.NOT_CANCELLABLE
                if cancellation_window_closed(row.inicio_utc, moment):
                    return ApprovalStatus.WINDOW_CLOSED
                conn.execute(
                    text(
                        "INSERT INTO aprobaciones_cancelacion_medico "
                        "(id, cita_id, aprobado_por, motivo, aprobado_en) "
                        "VALUES (:id, :cita, :admin, :motivo, :ahora)"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "cita": appointment_id,
                        "admin": approver_user_id,
                        "motivo": motivo,
                        "ahora": moment,
                    },
                )
        except IntegrityError as error:
            if not is_unique_violation(str(error.orig)):
                raise
            return ApprovalStatus.ALREADY_APPROVED
        return ApprovalStatus.APPROVED

    def expire_overdue_holds(self, now: datetime, limit: int) -> int:
        return retry_on_deadlock(lambda: self._expire_once(now, limit))

    def _expire_once(self, now: datetime, limit: int) -> int:
        """Expire one batch. READPAST skips holds another worker already claims."""
        moment = _utc_naive(now)
        with self._engine.begin() as conn:
            overdue = conn.execute(
                text(
                    "SELECT TOP (:limite) c.id, c.horario_id FROM citas c "
                    "WITH (UPDLOCK, READPAST, ROWLOCK) "
                    "WHERE c.estado = :pendiente AND c.expiracion_reserva <= :ahora "
                    "ORDER BY c.expiracion_reserva"
                ),
                {"limite": limit, "pendiente": _BOOKED, "ahora": moment},
            ).all()
            for row in overdue:
                _expire_one(conn, row, moment)
        return len(overdue)


def _expire_one(conn, row, moment: datetime) -> None:
    """Expire one overdue pending hold and free its slot. The caller holds the row lock."""
    appointment_id = _canonical(row.id)
    expired = conn.execute(
        text(
            "UPDATE citas SET estado = 'EXPIRADA' "
            "WHERE id = :id AND estado = :pendiente AND expiracion_reserva <= :ahora"
        ),
        {"id": row.id, "pendiente": _BOOKED, "ahora": moment},
    ).rowcount
    if expired != 1:
        # The row is locked by this transaction, so this cannot happen: fail loudly.
        raise RuntimeError("Locked hold changed state during expiration")
    _free_appointment_slots(conn, appointment_id)
    _history(conn, appointment_id, None, _BOOKED, "EXPIRADA", moment)
    _outbox(
        conn,
        appointment_id,
        "cita.expirada",
        {
            "cita_id": appointment_id,
            "horario_id": _canonical(row.horario_id),
            "estado": "EXPIRADA",
        },
        moment,
    )
    emit_cita_snapshot(conn, appointment_id, moment)


def _taken_by_another_laboratorist(
    conn, laboratorista_id: str, starts: list[datetime]
) -> set[datetime]:
    if not starts:
        return set()
    wanted = {_utc_naive(start): start for start in starts}
    rows = conn.execute(
        text(
            "SELECT h.inicio_utc FROM horarios_disponibles h "
            "JOIN agendas a ON a.id = h.agenda_id "
            "WHERE a.laboratorista_id IS NOT NULL AND a.laboratorista_id <> :u "
            "AND h.inicio_utc BETWEEN :desde AND :hasta"
        ),
        {"u": laboratorista_id, "desde": min(wanted), "hasta": max(wanted)},
    ).all()
    return {wanted[row.inicio_utc] for row in rows if row.inicio_utc in wanted}


def _claim_slots(conn, horario_id: str, servicio_id: str, now: datetime) -> bool:
    """Reserve every free slot the service takes, from this one on. All or nothing: a False answer
    means the caller's transaction must roll back, so nothing stays claimed."""
    start = conn.execute(
        text(
            "SELECT h.inicio_utc, COALESCE(a.medico_id, a.laboratorista_id) AS medico_id "
            "FROM horarios_disponibles h "
            "JOIN agendas a ON a.id = h.agenda_id WHERE h.id = :h"
        ),
        {"h": horario_id},
    ).first()
    duration = conn.execute(
        text("SELECT duracion_min FROM servicios_medicos WHERE id = :s"), {"s": servicio_id}
    ).scalar()
    if start is None or duration is None or start.inicio_utc <= now:
        return False
    begins, ends = start.inicio_utc, start.inicio_utc + timedelta(minutes=duration)
    for row in _slots_overlapping(conn, start.medico_id, begins, ends):
        if row.estado != "DISPONIBLE":
            # An expired hold on an overlapping slot is released first, as the start slot is.
            _release_expired_hold(conn, row.id, now)
    rows = _slots_overlapping(conn, start.medico_id, begins, ends)
    if not _covers(rows, begins, ends) or any(row.estado != "DISPONIBLE" for row in rows):
        return False
    for row in rows:
        claimed = conn.execute(
            text(
                "UPDATE horarios_disponibles SET estado = 'RESERVADO' "
                "WHERE id = :h AND estado = 'DISPONIBLE'"
            ),
            {"h": row.id},
        ).rowcount
        if claimed != 1:
            return False
    return True


def _slots_overlapping(conn, medico_id, begins: datetime, ends: datetime) -> list:
    return conn.execute(
        text(
            "SELECT x.id, x.estado, x.inicio_utc, x.fin_utc FROM horarios_disponibles x "
            "WITH (UPDLOCK, ROWLOCK) JOIN agendas a ON a.id = x.agenda_id "
            "WHERE COALESCE(a.medico_id, a.laboratorista_id) = :m AND x.inicio_utc < :fin "
            "AND x.fin_utc > :ini "
            "ORDER BY x.inicio_utc"
        ),
        {"m": medico_id, "ini": begins, "fin": ends},
    ).all()


def _covers(rows: list, begins: datetime, ends: datetime) -> bool:
    """True when the slots, ordered by start, leave no gap between begins and ends."""
    covered_until = begins
    for row in rows:
        if row.inicio_utc > covered_until:
            break
        covered_until = max(covered_until, row.fin_utc)
    return covered_until >= ends


def _free_appointment_slots(conn, appointment_id: str) -> None:
    """Free every slot the appointment holds: from its start, for the length of its service."""
    booked = conn.execute(
        text(
            "SELECT h.inicio_utc, COALESCE(a.medico_id, a.laboratorista_id) AS medico_id, "
            "s.duracion_min FROM citas c "
            "JOIN horarios_disponibles h ON h.id = c.horario_id "
            "JOIN agendas a ON a.id = h.agenda_id "
            "JOIN servicios_medicos s ON s.id = c.servicio_id WHERE c.id = :c"
        ),
        {"c": appointment_id},
    ).first()
    if booked is None:
        return
    conn.execute(
        text(
            "UPDATE x SET estado = 'DISPONIBLE' FROM horarios_disponibles x "
            "JOIN agendas a ON a.id = x.agenda_id "
            "WHERE COALESCE(a.medico_id, a.laboratorista_id) = :m AND x.estado = 'RESERVADO' "
            "AND x.inicio_utc < :fin AND x.fin_utc > :ini"
        ),
        {
            "m": booked.medico_id,
            "ini": booked.inicio_utc,
            "fin": booked.inicio_utc + timedelta(minutes=booked.duracion_min),
        },
    )


def _release_expired_hold(conn, horario_id: str, moment: datetime) -> None:
    """Expire the pending hold on this slot if it has ended, so the slot can be claimed now.

    The appointment is locked first. A hold that is still running is left alone, and a slot without
    a pending hold is a no-op. Runs inside the booking transaction, so two patients racing for the
    same slot still end with one claim.
    """
    overdue = conn.execute(
        text(
            "SELECT c.id, c.horario_id FROM citas AS c WITH (UPDLOCK, ROWLOCK) "
            "WHERE c.horario_id = :h AND c.estado = :pendiente AND c.expiracion_reserva <= :ahora"
        ),
        {"h": horario_id, "pendiente": _BOOKED, "ahora": moment},
    ).all()
    for row in overdue:
        _expire_one(conn, row, moment)


_SUMMARY_SELECT = "SELECT c.id, c.estado, h.inicio_utc, h.fin_utc "
# Listings name where each appointment is attended: the agenda's consultorio and its sede.
# agendas.consultorio_id is NOT NULL, so these joins never drop a row.
_AGENDA_SUMMARY_SELECT = (
    "SELECT c.id, c.estado, h.inicio_utc, h.fin_utc, c.paciente_id, "
    "pu.nombre AS paciente_nombre, pu.apellido AS paciente_apellido, "
    "co.id AS consultorio_id, co.nombre AS consultorio_nombre, "
    "s.id AS sede_id, s.nombre AS sede_nombre "
)
# Patient listing: the doctor of each row, for contact. Ownership: citas.paciente_id -> pacientes.
_PATIENT_SUMMARY_SELECT = (
    "SELECT c.id, c.estado, h.inicio_utc, h.fin_utc, COALESCE(m.id, "
    "a.laboratorista_id) AS medico_id, "
    "mu.nombre AS medico_nombre, mu.apellido AS medico_apellido, "
    "m.registro_profesional AS medico_registro, mu.telefono AS medico_telefono, "
    "(SELECT TOP (1) p2.id FROM pagos AS p2 JOIN facturas AS f2 ON f2.id = p2.factura_id "
    "WHERE f2.cita_id = c.id AND p2.estado = 'CONFIRMADO' ORDER BY p2.creado_en DESC) AS pago_id, "
    "(SELECT TOP (1) r.estado FROM reembolsos AS r JOIN pagos AS p3 ON p3.id = r.pago_id "
    "JOIN facturas AS f3 ON f3.id = p3.factura_id WHERE f3.cita_id = c.id "
    "ORDER BY CASE WHEN r.estado IN ('PENDIENTE', 'PROCESADO') THEN 0 ELSE 1 END, "
    "r.solicitado_en DESC) AS reembolso_estado, "
    "co.id AS consultorio_id, co.nombre AS consultorio_nombre, "
    "s.id AS sede_id, s.nombre AS sede_nombre "
)
_PATIENT_SOURCE = (
    "FROM citas c JOIN pacientes p ON p.id = c.paciente_id "
    "JOIN horarios_disponibles h ON h.id = c.horario_id "
    "JOIN agendas a ON a.id = h.agenda_id "
    "JOIN consultorios co ON co.id = a.consultorio_id JOIN sedes s ON s.id = co.sede_id "
    "LEFT JOIN medicos m ON m.id = a.medico_id "
    "JOIN usuarios mu ON mu.id = COALESCE(m.usuario_id, a.laboratorista_id) "
    "WHERE p.usuario_id = :usuario "
)
# Agenda ownership: slot -> agenda -> medico -> usuario.
_AGENDA_SOURCE = (
    "FROM citas c JOIN horarios_disponibles h ON h.id = c.horario_id "
    "JOIN agendas a ON a.id = h.agenda_id "
    "JOIN consultorios co ON co.id = a.consultorio_id JOIN sedes s ON s.id = co.sede_id "
    "LEFT JOIN medicos m ON m.id = a.medico_id "
    "JOIN pacientes pa ON pa.id = c.paciente_id JOIN usuarios pu ON pu.id = pa.usuario_id "
    "WHERE m.usuario_id = :usuario "
)
# Laboratory agenda: the sample collections of the staff member in charge (no doctor owns them).
_LABORATORY_SOURCE = (
    "FROM citas c JOIN horarios_disponibles h ON h.id = c.horario_id "
    "JOIN agendas a ON a.id = h.agenda_id "
    "JOIN consultorios co ON co.id = a.consultorio_id JOIN sedes s ON s.id = co.sede_id "
    "JOIN pacientes pa ON pa.id = c.paciente_id JOIN usuarios pu ON pu.id = pa.usuario_id "
    "WHERE a.laboratorista_id = :usuario "
)
# Cancellation review: the doctor's identity and approval status only. No patient, no phone.
_CANDIDATE_SELECT = (
    "SELECT c.id, c.estado, h.inicio_utc, h.fin_utc, COALESCE(m.id, "
    "a.laboratorista_id) AS medico_id, "
    "mu.nombre AS medico_nombre, mu.apellido AS medico_apellido, "
    "m.registro_profesional AS medico_registro, "
    "CASE WHEN acm.id IS NOT NULL THEN 1 ELSE 0 END AS tiene_aprobacion "
)
_CANDIDATE_SOURCE = (
    "FROM citas c JOIN horarios_disponibles h ON h.id = c.horario_id "
    "JOIN agendas a ON a.id = h.agenda_id LEFT JOIN medicos m ON m.id = a.medico_id "
    "JOIN usuarios mu ON mu.id = COALESCE(m.usuario_id, a.laboratorista_id) "
    "LEFT JOIN aprobaciones_cancelacion_medico acm ON acm.cita_id = c.id "
    "WHERE 1=1 "
)
_APPOINTMENT_SELECT = (
    "SELECT c.id, c.clave_idempotencia, c.horario_id, c.servicio_id, c.estado, c.motivo, "
    "c.expiracion_reserva, p.usuario_id AS patient_user_id "
    "FROM citas c JOIN pacientes p ON p.id = c.paciente_id "
)
# Doctor ownership of an appointment: citas -> horarios_disponibles -> agendas -> medicos.
_AGENDA_OWNER = text(
    "SELECT 1 FROM citas c JOIN horarios_disponibles h ON h.id = c.horario_id "
    "JOIN agendas a ON a.id = h.agenda_id LEFT JOIN medicos m ON m.id = a.medico_id "
    "WHERE c.id = :cita AND m.usuario_id = :usuario"
)


_DOCTOR_SLOT = text(
    "SELECT COALESCE(m.id, a.laboratorista_id) AS medico_id, h.inicio_utc FROM citas c "
    "JOIN horarios_disponibles h ON h.id = c.horario_id "
    "JOIN agendas a ON a.id = h.agenda_id LEFT JOIN medicos m ON m.id = a.medico_id "
    "WHERE c.id = :cita"
)
# Serializes doctor cancellations of one doctor, so two concurrent requests cannot both pass
# the monthly quota.
_LOCK_MEDICO = text("SELECT id FROM medicos WITH (UPDLOCK, ROWLOCK) WHERE id = :medico")
_DOCTOR_CANCELS_IN_MONTH = text(
    "SELECT COUNT(*) FROM citas c JOIN horarios_disponibles h ON h.id = c.horario_id "
    "JOIN agendas a ON a.id = h.agenda_id "
    "WHERE COALESCE(a.medico_id, a.laboratorista_id) = :medico AND c.estado = 'CANCELADA' "
    "AND c.motivo_cancelacion_codigo IN ('IMPREVISTO_MEDICO', 'OTRO_MEDICO') "
    "AND c.cancelada_en >= :desde AND c.cancelada_en < :hasta"
)
_HAS_APPROVAL = text("SELECT 1 FROM aprobaciones_cancelacion_medico WHERE cita_id = :cita")


def _doctor_blockers(conn: Connection, command: CancelCommand, cita_id) -> tuple[str, ...]:
    """Limits a doctor's cancellation must clear; an admin approval for the appointment clears
    them all. Counts only earlier doctor cancellations of the same doctor in the UTC month."""
    slot = conn.execute(_DOCTOR_SLOT, {"cita": cita_id}).one()
    conn.execute(_LOCK_MEDICO, {"medico": slot.medico_id}).first()
    if conn.execute(_HAS_APPROVAL, {"cita": cita_id}).first() is not None:
        return ()
    desde, hasta = month_bounds(command.now)
    cancellations = conn.execute(
        _DOCTOR_CANCELS_IN_MONTH,
        {
            "medico": slot.medico_id,
            "desde": _utc_naive(desde),
            "hasta": _utc_naive(hasta),
        },
    ).scalar_one()
    return doctor_cancellation_blockers(
        now=command.now,
        slot_start=_utc_aware(slot.inicio_utc),
        cancellations_this_month=cancellations,
    )


def _may_cancel(conn: Connection, command: CancelCommand, row) -> bool:
    """The patient who owns the appointment, or the doctor whose agenda holds it."""
    if not command.as_medico:
        return _canonical(row.patient_user_id) == command.actor_user_id
    owned = conn.execute(
        _AGENDA_OWNER, {"cita": command.appointment_id, "usuario": command.actor_user_id}
    ).first()
    return owned is not None
