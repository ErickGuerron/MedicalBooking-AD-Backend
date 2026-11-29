"""Administrator edits and logical account status against the isolated test database."""

import uuid

import pytest
from sqlalchemy import text

from tests.integration.test_users_listing_api import (
    _email,
    _headers,
    _user,
)
from tests.integration.test_users_listing_api import app as app
from tests.integration.test_users_listing_api import engine as engine

pytestmark = pytest.mark.integration


def test_edit_preserves_password_and_profile_and_rejects_duplicate(app, engine):
    admin = _user(engine, ("ADMINISTRADOR",))
    target = _user(engine, ("PACIENTE",))
    headers = _headers(app, admin)
    with engine.connect() as conn:
        profile = conn.execute(
            text("SELECT id FROM pacientes WHERE usuario_id = :u"), {"u": target}
        ).scalar()
        password = conn.execute(
            text("SELECT password_hash FROM credenciales_usuario WHERE usuario_id = :u"),
            {"u": target},
        ).scalar()
    email = f"edited-{uuid.uuid4().hex}@synthetic.test"
    body = {
        "email": email,
        "first_name": "Ana Maria",
        "last_name": "Perez",
        "roles": ["LABORATORISTA"],
    }
    client = app.test_client()
    response = client.put(f"/api/v1/users/{target}", headers=headers, json=body)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["roles"] == ["LABORATORISTA"]
    assert response.get_json()["email"] == email
    # The same address on the same account is valid.
    assert client.put(f"/api/v1/users/{target}", headers=headers, json=body).status_code == 200
    body["email"] = _email(engine, admin)
    assert client.put(f"/api/v1/users/{target}", headers=headers, json=body).status_code == 409
    with engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT id FROM pacientes WHERE usuario_id = :u"), {"u": target}
            ).scalar()
            == profile
        )
        assert (
            conn.execute(
                text("SELECT password_hash FROM credenciales_usuario WHERE usuario_id = :u"),
                {"u": target},
            ).scalar()
            == password
        )
        assert (
            conn.execute(text("SELECT email FROM usuarios WHERE id = :u"), {"u": target}).scalar()
            == email
        )
        assert (
            conn.execute(
                text(
                    "SELECT COUNT(*) FROM eventos_outbox WHERE agregado_id = :u "
                    "AND tipo_evento = 'usuario.actualizado'"
                ),
                {"u": target},
            ).scalar()
            >= 1
        )


def test_status_blocks_existing_session_then_can_reactivate(app, engine):
    admin = _user(engine, ("ADMINISTRADOR",))
    target = _user(engine, ("LABORATORISTA",))
    headers = _headers(app, admin)
    target_headers = _headers(app, target)
    client = app.test_client()
    path = f"/api/v1/users/{target}/status"
    assert client.patch(path, headers=headers, json={"activo": False}).status_code == 200
    assert client.get("/api/v1/me", headers=target_headers).status_code == 401
    assert client.patch(path, headers=headers, json={"activo": True}).status_code == 200
    assert client.get("/api/v1/me", headers=target_headers).status_code == 200
    assert client.patch(path, headers=headers, json={"activo": "false"}).status_code == 422
    assert (
        client.patch(
            f"/api/v1/users/{admin}/status", headers=headers, json={"activo": False}
        ).status_code
        == 409
    )


def test_edit_requires_admin_and_validates_names_email_and_missing_user(app, engine):
    admin = _user(engine, ("ADMINISTRADOR",))
    target = _user(engine, ("LABORATORISTA",))
    headers = _headers(app, admin)
    client = app.test_client()
    body = {
        "email": f"valid-{uuid.uuid4().hex}@synthetic.test",
        "first_name": "Ana",
        "last_name": "Perez",
        "roles": ["LABORATORISTA"],
    }
    path = f"/api/v1/users/{target}"
    assert client.put(path, json=body).status_code == 401
    assert client.put(path, headers=_headers(app, target), json=body).status_code == 403
    assert (
        client.put(path, headers=headers, json={**body, "email": body["email"] + " "}).status_code
        == 422
    )
    assert (
        client.put(path, headers=headers, json={**body, "first_name": "Ana  Maria"}).status_code
        == 422
    )
    assert (
        client.put(f"/api/v1/users/{uuid.uuid4()}", headers=headers, json=body).status_code == 404
    )
    assert (
        client.patch(
            f"{path}/status", headers=_headers(app, target), json={"activo": False}
        ).status_code
        == 403
    )


def test_promoting_to_doctor_requires_registration_and_creates_profile(app, engine):
    admin = _user(engine, ("ADMINISTRADOR",))
    target = _user(engine, ("LABORATORISTA",))
    headers = _headers(app, admin)
    client = app.test_client()
    body = {
        "email": _email(engine, target),
        "first_name": "Ana",
        "last_name": "Perez",
        "roles": ["MEDICO"],
    }
    path = f"/api/v1/users/{target}"
    assert client.put(path, headers=headers, json=body).status_code == 422
    body["registro_profesional"] = f"QA-{uuid.uuid4().hex}"
    assert client.put(path, headers=headers, json=body).status_code == 200
    body.pop("registro_profesional")
    assert client.put(path, headers=headers, json=body).status_code == 200
    with engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT COUNT(*) FROM medicos WHERE usuario_id = :u"),
                {"u": target},
            ).scalar()
            == 1
        )
