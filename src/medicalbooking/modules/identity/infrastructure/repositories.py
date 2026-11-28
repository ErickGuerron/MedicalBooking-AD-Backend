"""SQL Server adapter for the identity ports. Parameterized SQL only."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from medicalbooking.modules.identity.application.ports import (
    DEFAULT_APPOINTMENT_MINUTES,
    AccessProfile,
    CredentialRecord,
    NewUser,
    UserSummary,
)
from medicalbooking.modules.identity.domain.policies import (
    LOCK_DURATION,
    MAX_FAILED_LOGINS,
)
from medicalbooking.shared.domain.errors import Conflict, NotFound, ValidationFailed
from medicalbooking.shared.infrastructure.outbox import append_outbox
from medicalbooking.shared.infrastructure.sql_errors import is_unique_violation


def _canonical(value: object) -> str:
    """SQL Server returns GUIDs in upper case; tokens carry lower case. Compare canonically."""
    return str(uuid.UUID(str(value)))


class SqlUserDirectory:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def find_credentials_by_email(self, email: str) -> CredentialRecord | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT u.id, u.estado, u.bloqueado_hasta, c.password_hash, "
                    "c.intentos_fallidos "
                    "FROM usuarios u "
                    "LEFT JOIN credenciales_usuario c ON c.usuario_id = u.id "
                    "WHERE u.email = :email"
                ),
                {"email": email},
            ).first()
        if row is None:
            return None
        return CredentialRecord(
            user_id=_canonical(row.id),
            email=email,
            status=row.estado,
            password_hash=row.password_hash,
            failed_attempts=row.intentos_fallidos or 0,
            locked_until=row.bloqueado_hasta.replace(tzinfo=UTC) if row.bloqueado_hasta else None,
        )

    def register_failed_login(self, user_id: str, now: datetime) -> None:
        """Mirror of policies.failure_outcome, applied atomically in SQL.

        The counter update and the lock update run in one transaction, so concurrent
        failures for one account are all counted.
        """
        at = now.astimezone(UTC).replace(tzinfo=None)
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE c SET c.intentos_fallidos = CASE "
                    "WHEN u.bloqueado_hasta IS NOT NULL AND u.bloqueado_hasta <= :ahora "
                    "THEN 1 ELSE c.intentos_fallidos + 1 END "
                    "FROM credenciales_usuario c JOIN usuarios u ON u.id = c.usuario_id "
                    "WHERE c.usuario_id = :u"
                ),
                {"ahora": at, "u": user_id},
            )
            # A new window opened above (expired lock) must not keep the stale timestamp,
            # otherwise every later failure would restart the count at one.
            conn.execute(
                text(
                    "UPDATE usuarios SET bloqueado_hasta = NULL "
                    "WHERE id = :u AND bloqueado_hasta IS NOT NULL AND bloqueado_hasta <= :ahora"
                ),
                {"ahora": at, "u": user_id},
            )
            conn.execute(
                text(
                    "UPDATE u SET u.bloqueado_hasta = :hasta "
                    "FROM usuarios u JOIN credenciales_usuario c ON c.usuario_id = u.id "
                    "WHERE u.id = :u AND c.intentos_fallidos >= :maximo"
                ),
                {
                    "hasta": at + LOCK_DURATION,
                    "u": user_id,
                    "maximo": MAX_FAILED_LOGINS,
                },
            )

    def update_password_hash(self, user_id: str, password_hash: str) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE credenciales_usuario SET password_hash = :h, intentos_fallidos = 0, "
                    "actualizado_en = SYSUTCDATETIME() WHERE usuario_id = :u"
                ),
                {"h": password_hash, "u": user_id},
            )
            conn.execute(
                text("UPDATE usuarios SET bloqueado_hasta = NULL WHERE id = :u"),
                {"u": user_id},
            )

    def reset_failed_logins(self, user_id: str) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE credenciales_usuario SET intentos_fallidos = 0 "
                    "WHERE usuario_id = :u AND intentos_fallidos <> 0"
                ),
                {"u": user_id},
            )
            conn.execute(
                text(
                    "UPDATE usuarios SET bloqueado_hasta = NULL "
                    "WHERE id = :u AND bloqueado_hasta IS NOT NULL"
                ),
                {"u": user_id},
            )

    def load_access(self, user_id: str) -> AccessProfile | None:
        with self._engine.connect() as conn:
            account = conn.execute(
                text("SELECT estado FROM usuarios WHERE id = :id"), {"id": user_id}
            ).first()
            if account is None:
                return None
            # .all() drains each result before the next query: ODBC rejects a second
            # statement while a lazy result is still open on the same connection.
            roles = (
                conn.execute(
                    text(
                        "SELECT r.nombre FROM usuarios_roles ur "
                        "JOIN roles r ON r.id = ur.rol_id WHERE ur.usuario_id = :id"
                    ),
                    {"id": user_id},
                )
                .scalars()
                .all()
            )
            permissions = (
                conn.execute(
                    text(
                        "SELECT DISTINCT p.codigo FROM usuarios_roles ur "
                        "JOIN roles_permisos rp ON rp.rol_id = ur.rol_id "
                        "JOIN permisos p ON p.id = rp.permiso_id "
                        "WHERE ur.usuario_id = :id"
                    ),
                    {"id": user_id},
                )
                .scalars()
                .all()
            )
            return AccessProfile(
                user_id=user_id,
                status=account.estado,
                roles=frozenset(roles),
                permissions=frozenset(permissions),
            )

    def find_patient_owner(self, patient_id: str) -> str | None:
        with self._engine.connect() as conn:
            value = conn.execute(
                text("SELECT usuario_id FROM pacientes WHERE id = :id"),
                {"id": patient_id},
            ).scalar()
        return None if value is None else _canonical(value)

    def has_active_patient_access(self, clinician_user_id: str, patient_id: str) -> bool:
        with self._engine.connect() as conn:
            found = conn.execute(
                text(
                    "SELECT 1 FROM accesos_paciente ap "
                    "JOIN medicos m ON m.id = ap.medico_id "
                    "WHERE m.usuario_id = :clinician AND ap.paciente_id = :patient "
                    "AND ap.revocado_en IS NULL "
                    "AND (ap.expira_en IS NULL OR ap.expira_en > SYSUTCDATETIME())"
                ),
                {"clinician": clinician_user_id, "patient": patient_id},
            ).first()
        return found is not None

    def create_user(self, new_user: NewUser) -> None:
        self._create(new_user, verification=None)

    def update_user(
        self,
        actor_id: str,
        user_id: str,
        email: str,
        first_name: str,
        last_name: str,
        roles: tuple[str, ...],
        registration: str | None,
    ) -> None:
        try:
            with self._engine.begin() as conn:
                _lock_user(conn, user_id)
                if (
                    conn.execute(
                        text("SELECT id FROM usuarios WHERE email = :email AND id <> :u"),
                        {"email": email, "u": user_id},
                    ).first()
                    is not None
                ):
                    raise Conflict("Email already registered", code="EMAIL_DUPLICATE")
                conn.execute(
                    text(
                        "UPDATE usuarios SET email = :email, nombre = :first, apellido = :last, "
                        "actualizado_en = SYSUTCDATETIME() WHERE id = :u"
                    ),
                    {
                        "u": user_id,
                        "email": email,
                        "first": first_name,
                        "last": last_name,
                    },
                )
                role_ids = []
                for role in roles:
                    role_id = conn.execute(
                        text("SELECT id FROM roles WHERE nombre = :r"), {"r": role}
                    ).scalar()
                    if role_id is None:
                        raise ValidationFailed("Unknown role")
                    role_ids.append(role_id)
                if "MEDICO" in roles:
                    doctor = conn.execute(
                        text("SELECT id FROM medicos WHERE usuario_id = :u"),
                        {"u": user_id},
                    ).scalar()
                    if doctor is None:
                        value = (registration or "").strip()
                        if not value or len(value) > 80:
                            raise ValidationFailed(
                                "A new MEDICO profile needs registro_profesional"
                            )
                        conn.execute(
                            text(
                                "INSERT INTO medicos "
                                "(id, usuario_id, registro_profesional, duracion_cita_min, activo) "
                                "VALUES (NEWID(), :u, :r, :minutes, 1)"
                            ),
                            {
                                "u": user_id,
                                "r": value,
                                "minutes": DEFAULT_APPOINTMENT_MINUTES,
                            },
                        )
                # Profiles are retained when their role is removed: clinical references survive.
                if "PACIENTE" in roles:
                    conn.execute(
                        text(
                            "IF NOT EXISTS (SELECT 1 FROM pacientes WHERE usuario_id = :u) "
                            "INSERT INTO pacientes (id, usuario_id, creado_en) "
                            "VALUES (NEWID(), :u, SYSUTCDATETIME())"
                        ),
                        {"u": user_id},
                    )
                conn.execute(
                    text("DELETE FROM usuarios_roles WHERE usuario_id = :u"),
                    {"u": user_id},
                )
                for role_id in role_ids:
                    conn.execute(
                        text("INSERT INTO usuarios_roles (usuario_id, rol_id) VALUES (:u, :r)"),
                        {"u": user_id, "r": role_id},
                    )
                _sync_doctor_status(conn, user_id)
                _record_user_change(conn, actor_id, user_id, "editar")
        except IntegrityError as error:
            if is_unique_violation(str(error.orig)):
                raise Conflict(
                    "Email or professional registration already registered",
                    code="USER_DUPLICATE",
                ) from None
            raise

    def set_user_active(self, actor_id: str, user_id: str, active: bool) -> None:
        with self._engine.begin() as conn:
            _lock_user(conn, user_id)
            conn.execute(
                text(
                    "UPDATE usuarios SET estado = :state, actualizado_en = SYSUTCDATETIME() "
                    "WHERE id = :u"
                ),
                {"u": user_id, "state": "ACTIVO" if active else "INACTIVO"},
            )
            if not active:
                # An old activation email must never undo an administrator's deactivation.
                conn.execute(
                    text(
                        "UPDATE verificaciones_correo SET expira_en = SYSUTCDATETIME() "
                        "WHERE usuario_id = :u AND expira_en > SYSUTCDATETIME()"
                    ),
                    {"u": user_id},
                )
            _sync_doctor_status(conn, user_id)
            _record_user_change(conn, actor_id, user_id, "activar" if active else "desactivar")

    def find_user(self, user_id: str) -> UserSummary | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT u.id, u.email, u.nombre, u.apellido, u.estado, "
                    "(SELECT STRING_AGG(r.nombre, ',') FROM usuarios_roles ur "
                    "JOIN roles r ON r.id = ur.rol_id WHERE ur.usuario_id = u.id) AS roles "
                    "FROM usuarios u WHERE u.id = :id"
                ),
                {"id": user_id},
            ).first()
        if row is None:
            return None
        return UserSummary(
            user_id=_canonical(row.id),
            email=row.email,
            first_name=row.nombre,
            last_name=row.apellido,
            status=row.estado,
            roles=tuple(sorted(name for name in (row.roles or "").split(",") if name)),
        )

    def list_users(self, limit: int, offset: int) -> list[UserSummary]:
        """One page ordered by email. Credentials are never selected.

        Role names come from the fixed roles catalogue and contain no commas, so
        STRING_AGG keeps the page to a single round trip.
        """
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT u.id, u.email, u.nombre, u.apellido, u.estado, "
                    "(SELECT STRING_AGG(r.nombre, ',') FROM usuarios_roles ur "
                    "JOIN roles r ON r.id = ur.rol_id WHERE ur.usuario_id = u.id) AS roles "
                    "FROM usuarios u ORDER BY u.email "
                    "OFFSET :saltar ROWS FETCH NEXT :cantidad ROWS ONLY"
                ),
                {"saltar": offset, "cantidad": limit},
            ).all()
        return [
            UserSummary(
                user_id=_canonical(row.id),
                email=row.email,
                first_name=row.nombre,
                last_name=row.apellido,
                status=row.estado,
                roles=tuple(sorted(name for name in (row.roles or "").split(",") if name)),
            )
            for row in rows
        ]

    def document_taken(self, document_type: str, document_number: str) -> bool:
        with self._engine.connect() as conn:
            found = conn.execute(
                text(
                    "SELECT 1 FROM pacientes "
                    "WHERE tipo_documento = :tipo AND numero_documento = :numero"
                ),
                {"tipo": document_type, "numero": document_number},
            ).first()
        return found is not None

    def create_pending_patient(self, new_user: NewUser, token_hash: str, valid_hours: int) -> None:
        self._create(new_user, verification=(token_hash, valid_hours))

    def consume_verification(self, token_hash: str) -> bool:
        """Activate the account behind a valid token, marking the token used atomically.

        A token used in the last ten minutes still answers success for a patient account,
        so a repeated
        request (a reloaded page, a mail client that opens the link first) does not show a failure.
        Only the first use changes the account and emits the event.
        """
        grace_minutes = -10
        with self._engine.begin() as conn:
            row = conn.execute(
                text(
                    "SELECT id, usuario_id, usado_en FROM verificaciones_correo "
                    "WITH (UPDLOCK, ROWLOCK) "
                    "WHERE token_hash = :hash AND expira_en > SYSUTCDATETIME() "
                    "AND (usado_en IS NULL OR usado_en >= DATEADD(MINUTE, :grace, "
                    "SYSUTCDATETIME())) "
                    "AND EXISTS (SELECT 1 FROM usuarios_roles ur JOIN roles r ON r.id = ur.rol_id "
                    "WHERE ur.usuario_id = verificaciones_correo.usuario_id "
                    "AND r.nombre = 'PACIENTE')"
                ),
                {"hash": token_hash, "grace": grace_minutes},
            ).first()
            if row is None:
                return False
            if row.usado_en is not None:
                return True
            conn.execute(
                text("UPDATE verificaciones_correo SET usado_en = SYSUTCDATETIME() WHERE id = :id"),
                {"id": row.id},
            )
            conn.execute(
                text(
                    "UPDATE usuarios SET estado = 'ACTIVO', actualizado_en = SYSUTCDATETIME() "
                    "WHERE id = :u"
                ),
                {"u": row.usuario_id},
            )
            append_outbox(
                conn,
                "usuario",
                str(row.usuario_id),
                "usuario.activado",
                {"usuario": {"id": str(row.usuario_id), "estado": "ACTIVO"}},
                datetime.now(UTC).replace(tzinfo=None),
            )
            return True

    def verification_state(self, token_hash: str) -> str:
        """Why a link cannot be used now: INVALID (unknown), USED, EXPIRED, or VALID."""
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT usado_en, CASE WHEN expira_en > SYSUTCDATETIME() THEN 1 ELSE 0 END "
                    "AS vigente "
                    "FROM verificaciones_correo WHERE token_hash = :hash"
                ),
                {"hash": token_hash},
            ).first()
        if row is None:
            return "INVALID"
        if row.usado_en is not None:
            return "USED"
        if not row.vigente:
            return "EXPIRED"
        return "VALID"

    def create_password_reset(self, user_id: str, token_hash: str, valid_minutes: int) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE restablecimientos_contrasena SET usado_en = SYSUTCDATETIME() "
                    "WHERE usuario_id = :u AND usado_en IS NULL"
                ),
                {"u": user_id},
            )
            conn.execute(
                text(
                    "INSERT INTO restablecimientos_contrasena (id, usuario_id, "
                    "token_hash, creado_en, expira_en) "
                    "VALUES (NEWID(), :u, :hash, SYSUTCDATETIME(), DATEADD(MINUTE, :minutes, "
                    "SYSUTCDATETIME()))"
                ),
                {"u": user_id, "hash": token_hash, "minutes": valid_minutes},
            )

    def password_reset_state(self, token_hash: str) -> str:
        """Why a reset link cannot be used now: INVALID (unknown), USED, EXPIRED, or VALID."""
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT usado_en, CASE WHEN expira_en > SYSUTCDATETIME() THEN 1 ELSE 0 END "
                    "AS vigente "
                    "FROM restablecimientos_contrasena WHERE token_hash = :hash"
                ),
                {"hash": token_hash},
            ).first()
        if row is None:
            return "INVALID"
        if row.usado_en is not None:
            return "USED"
        if not row.vigente:
            return "EXPIRED"
        return "VALID"

    def consume_password_reset(self, token_hash: str, password_hash: str) -> bool:
        """Set the new password behind a valid link, once. Only active accounts can reset."""
        with self._engine.begin() as conn:
            row = conn.execute(
                text(
                    "SELECT r.id, r.usuario_id FROM restablecimientos_contrasena r "
                    "WITH (UPDLOCK, ROWLOCK) "
                    "JOIN usuarios u ON u.id = r.usuario_id "
                    "WHERE r.token_hash = :hash AND r.usado_en IS NULL "
                    "AND r.expira_en > SYSUTCDATETIME() AND u.estado = 'ACTIVO'"
                ),
                {"hash": token_hash},
            ).first()
            if row is None:
                return False
            conn.execute(
                text(
                    "UPDATE restablecimientos_contrasena SET usado_en = SYSUTCDATETIME() "
                    "WHERE id = :id"
                ),
                {"id": row.id},
            )
            conn.execute(
                text(
                    "UPDATE credenciales_usuario SET password_hash = :hash, intentos_fallidos = 0, "
                    "actualizado_en = SYSUTCDATETIME() WHERE usuario_id = :u"
                ),
                {"hash": password_hash, "u": row.usuario_id},
            )
            conn.execute(
                text("UPDATE usuarios SET bloqueado_hasta = NULL WHERE id = :u"),
                {"u": row.usuario_id},
            )
            return True

    def create_pending_staff(self, new_user: NewUser, token_hash: str, valid_hours: int) -> None:
        self._create(new_user, verification=(token_hash, valid_hours))

    def activate_staff(self, token_hash: str, password_hash: str) -> bool:
        """Set the password of an inactive staff account and activate it, behind a valid token.

        Patient tokens never qualify: patients activate through consume_verification only.
        """
        with self._engine.begin() as conn:
            row = conn.execute(
                text(
                    "SELECT v.id, v.usuario_id FROM verificaciones_correo v "
                    "WITH (UPDLOCK, ROWLOCK) "
                    "JOIN usuarios u ON u.id = v.usuario_id "
                    "WHERE v.token_hash = :hash AND v.usado_en IS NULL "
                    "AND v.expira_en > SYSUTCDATETIME() AND u.estado = 'INACTIVO' "
                    "AND NOT EXISTS (SELECT 1 FROM usuarios_roles ur JOIN roles r ON r.id = "
                    "ur.rol_id "
                    "WHERE ur.usuario_id = v.usuario_id AND r.nombre = 'PACIENTE')"
                ),
                {"hash": token_hash},
            ).first()
            if row is None:
                return False
            conn.execute(
                text("UPDATE verificaciones_correo SET usado_en = SYSUTCDATETIME() WHERE id = :id"),
                {"id": row.id},
            )
            conn.execute(
                text(
                    "UPDATE credenciales_usuario SET password_hash = :hash, "
                    "actualizado_en = SYSUTCDATETIME() WHERE usuario_id = :u"
                ),
                {"hash": password_hash, "u": row.usuario_id},
            )
            conn.execute(
                text(
                    "UPDATE usuarios SET estado = 'ACTIVO', actualizado_en = SYSUTCDATETIME() "
                    "WHERE id = :u"
                ),
                {"u": row.usuario_id},
            )
            append_outbox(
                conn,
                "usuario",
                str(row.usuario_id),
                "usuario.activado",
                {"usuario": {"id": str(row.usuario_id), "estado": "ACTIVO"}},
                datetime.now(UTC).replace(tzinfo=None),
            )
            return True

    def _create(self, new_user: NewUser, verification: tuple[str, int] | None) -> None:
        try:
            with self._engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO usuarios "
                        "(id, email, nombre, apellido, estado, telefono, "
                        "creado_en, actualizado_en) "
                        "VALUES (:id, :email, :nombre, :apellido, :estado, :telefono, "
                        "SYSUTCDATETIME(), SYSUTCDATETIME())"
                    ),
                    {
                        "id": new_user.user_id,
                        "email": new_user.email,
                        "nombre": new_user.first_name,
                        "apellido": new_user.last_name,
                        "estado": new_user.status,
                        "telefono": new_user.phone,
                    },
                )
                conn.execute(
                    text(
                        "INSERT INTO credenciales_usuario "
                        "(usuario_id, password_hash, actualizado_en) "
                        "VALUES (:id, :hash, SYSUTCDATETIME())"
                    ),
                    {"id": new_user.user_id, "hash": new_user.password_hash},
                )
                role_ids: list[int] = []
                paciente_id: str | None = None
                for role in new_user.roles:
                    role_id = conn.execute(
                        text("SELECT id FROM roles WHERE nombre = :nombre"),
                        {"nombre": role},
                    ).scalar()
                    if role_id is None:
                        raise ValidationFailed(f"Unknown role: {role}")
                    conn.execute(
                        text("INSERT INTO usuarios_roles (usuario_id, rol_id) VALUES (:u, :r)"),
                        {"u": new_user.user_id, "r": role_id},
                    )
                    role_ids.append(int(role_id))
                    if role == "PACIENTE":
                        paciente_id = str(uuid.uuid4())
                        conn.execute(
                            text(
                                "INSERT INTO pacientes "
                                "(id, usuario_id, sexo_registrado, fecha_nacimiento, "
                                "tipo_documento, numero_documento, creado_en) "
                                "VALUES (:id, :u, :sexo, :nacimiento, :tipo, :numero, "
                                "SYSUTCDATETIME())"
                            ),
                            {
                                "id": paciente_id,
                                "u": new_user.user_id,
                                "sexo": new_user.sex,
                                "nacimiento": new_user.birth_date,
                                "tipo": new_user.document_type,
                                "numero": new_user.document_number,
                            },
                        )
                if new_user.professional_registration is not None:
                    _insert_medico(conn, new_user)
                if verification is not None:
                    token_hash, valid_hours = verification
                    conn.execute(
                        text(
                            "INSERT INTO verificaciones_correo "
                            "(id, usuario_id, token_hash, creado_en, expira_en) "
                            "VALUES (NEWID(), :u, :hash, SYSUTCDATETIME(), "
                            "DATEADD(HOUR, :horas, SYSUTCDATETIME()))"
                        ),
                        {
                            "u": new_user.user_id,
                            "hash": token_hash,
                            "horas": valid_hours,
                        },
                    )
                append_outbox(
                    conn,
                    "usuario",
                    str(new_user.user_id),
                    "usuario.creado",
                    {
                        "usuario": {
                            "id": str(new_user.user_id),
                            "estado": new_user.status,
                        },
                        "roles": sorted(role_ids),
                        "paciente": (
                            None
                            if paciente_id is None
                            else {
                                "id": paciente_id,
                                "usuario_id": str(new_user.user_id),
                                "nombre": new_user.first_name,
                                "apellido": new_user.last_name,
                            }
                        ),
                    },
                    datetime.now(UTC).replace(tzinfo=None),
                )
        except IntegrityError:
            # Unique email, or a concurrent request created the same account first.
            raise Conflict("An account with this email already exists") from None


def _insert_medico(conn: Connection, new_user: NewUser) -> None:
    """The clinician profile, written in the account's transaction so both exist or neither."""
    conn.execute(
        text(
            "INSERT INTO medicos (id, usuario_id, registro_profesional, duracion_cita_min, activo) "
            "VALUES (:id, :u, :registro, :minutos, 1)"
        ),
        {
            "id": str(uuid.uuid4()),
            "u": new_user.user_id,
            "registro": new_user.professional_registration,
            "minutos": DEFAULT_APPOINTMENT_MINUTES,
        },
    )


def _lock_user(conn: Connection, user_id: str) -> None:
    if (
        conn.execute(
            text("SELECT id FROM usuarios WITH (UPDLOCK, ROWLOCK) WHERE id = :u"),
            {"u": user_id},
        ).first()
        is None
    ):
        raise NotFound("User not found")


def _record_user_change(conn: Connection, actor_id: str, user_id: str, action: str) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    user = conn.execute(text("SELECT estado FROM usuarios WHERE id = :u"), {"u": user_id}).one()
    roles = list(
        conn.execute(
            text("SELECT rol_id FROM usuarios_roles WHERE usuario_id = :u ORDER BY rol_id"),
            {"u": user_id},
        ).scalars()
    )
    patient = conn.execute(
        text("SELECT id FROM pacientes WHERE usuario_id = :u"), {"u": user_id}
    ).scalar()
    payload = {
        "usuario": {"id": user_id, "estado": user.estado},
        "roles": roles,
        "paciente": None,
    }
    if patient is not None:
        names = conn.execute(
            text("SELECT nombre, apellido FROM usuarios WHERE id = :u"), {"u": user_id}
        ).one()
        payload["paciente"] = {
            "id": _canonical(patient),
            "usuario_id": user_id,
            "nombre": names.nombre,
            "apellido": names.apellido,
        }
    append_outbox(conn, "usuario", user_id, "usuario.actualizado", payload, now)
    conn.execute(
        text(
            "INSERT INTO auditoria_accesos "
            "(id, usuario_id, entidad, entidad_id, accion, fecha_evento, resultado) "
            "VALUES (NEWID(), :actor, 'usuario', :u, :action, :now, 'OK')"
        ),
        {"actor": actor_id, "u": user_id, "action": action, "now": now},
    )


def _sync_doctor_status(conn: Connection, user_id: str) -> None:
    conn.execute(
        text(
            "UPDATE medicos SET activo = CASE WHEN EXISTS ("
            "SELECT 1 FROM usuarios u JOIN usuarios_roles ur ON ur.usuario_id = u.id "
            "JOIN roles r ON r.id = ur.rol_id "
            "WHERE u.id = :u AND u.estado = 'ACTIVO' AND r.nombre = 'MEDICO') "
            "THEN 1 ELSE 0 END WHERE usuario_id = :u"
        ),
        {"u": user_id},
    )
