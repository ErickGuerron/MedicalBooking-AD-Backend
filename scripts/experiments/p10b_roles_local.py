"""Prueba 10(b), entorno local: autorización por roles, pertenencia (BOLA/IDOR), bloqueo de cuenta
y un intercambio SOAP real. Usa las cuentas de prueba de la migración 0007 (solo existen fuera de
producción).

    python scripts/experiments/p10b_roles_local.py
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
B = "http://localhost:18080"
c = httpx.Client(timeout=60)


def tok(email, pw):
    return {
        "Authorization": "Bearer "
        + c.post(B + "/api/v1/auth/login", json={"email": email, "password": pw}).json()[
            "access_token"
        ]
    }


def main():
    checks = []

    def check(n, esperado, obtenido, ok):
        checks.append({"verificacion": n, "esperado": esperado, "obtenido": obtenido, "cumple": ok})
        print("OK  " if ok else "FALLA", n, "->", obtenido)

    import time

    time.sleep(70)  # el límite de Nginx de 5 inicios de sesión por minuto debe estar vacío
    p1, p2 = tok("paciente1@test.com", "Password1"), tok("paciente2@test.com", "Password1")
    med = tok("medico1@test.com", "Password123")
    # Cita del paciente 1, para luego intentar leerla/cancelarla como paciente 2.
    servicio = c.get(B + "/api/v1/services", headers=p1).json()["items"][0]["id"]
    now = datetime.now(UTC)
    slot = c.get(
        B + "/api/v1/availability",
        headers=p1,
        params={
            "desde": (now + timedelta(hours=2)).isoformat(),
            "hasta": (now + timedelta(days=7)).isoformat(),
        },
    ).json()["items"][-1]
    r = c.post(
        B + "/api/v1/appointments",
        headers={**p1, "Idempotency-Key": str(uuid.uuid4())},
        json={"horario_id": slot["horario_id"], "servicio_id": servicio},
    )
    cita = r.json().get("id")
    check("Paciente reserva una cita", "201", str(r.status_code), r.status_code == 201)
    slot2 = c.get(
        B + "/api/v1/availability",
        headers=p2,
        params={
            "desde": (now + timedelta(hours=2)).isoformat(),
            "hasta": (now + timedelta(days=7)).isoformat(),
        },
    ).json()["items"][-1]
    key = str(uuid.uuid4())
    r1 = c.post(
        B + "/api/v1/appointments",
        headers={**p2, "Idempotency-Key": key},
        json={"horario_id": slot2["horario_id"], "servicio_id": servicio},
    )
    r2 = c.post(
        B + "/api/v1/appointments",
        headers={**p2, "Idempotency-Key": key},
        json={"horario_id": slot2["horario_id"], "servicio_id": servicio},
    )
    same = r1.json().get("id") == r2.json().get("id")
    check(
        "Reintento con la misma Idempotency-Key",
        "misma cita, sin duplicar",
        f"{r1.status_code} / {r2.status_code}, mismo id: {same}",
        r1.status_code in (200, 201) and same,
    )
    r = c.post(B + f"/api/v1/appointments/{cita}/cancel", headers=p2, json={})
    check(
        "Paciente 2 cancela la cita del paciente 1",
        "403/404 sin revelar",
        str(r.status_code),
        r.status_code in (403, 404),
    )
    r = c.get(B + f"/api/v1/lab/orders/{uuid.uuid4()}", headers=p2)
    check(
        "Paciente consulta una orden inexistente o ajena",
        "403",
        str(r.status_code),
        r.status_code == 403,
    )
    r = c.get(B + "/api/v1/users", headers=p1)
    check(
        "Paciente lista usuarios (permiso de administrador)",
        "403",
        str(r.status_code),
        r.status_code == 403,
    )
    r = c.post(
        B + "/api/v1/users",
        headers=p1,
        json={"email": "x@test.com", "nombre": "x", "apellido": "y", "rol": "ADMINISTRADOR"},
    )
    check("Paciente intenta crear usuarios", "403", str(r.status_code), r.status_code in (403, 422))
    r = c.get(
        B + "/api/v1/admin/reportes/resumen",
        headers=med,
        params={"desde": "2026-01-01", "hasta": "2026-12-31"},
    )
    check(
        "Médico consulta reportes administrativos", "403", str(r.status_code), r.status_code == 403
    )
    r = c.post(
        B + "/api/v1/services",
        headers=p1,
        json={"nombre": "x", "duracion_min": 10, "precio_base": 1},
    )
    check("Paciente crea servicios del catálogo", "403", str(r.status_code), r.status_code == 403)
    r = c.post(
        B + "/api/v1/appointments",
        headers={**p1, "Idempotency-Key": str(uuid.uuid4())},
        json={"horario_id": slot["horario_id"], "servicio_id": servicio, "campo_extra": 1},
    )
    check(
        "Campo desconocido en el cuerpo (asignación masiva)",
        "422",
        str(r.status_code),
        r.status_code == 422,
    )
    r = c.post(
        B + "/api/v1/appointments",
        headers={**p1, "Idempotency-Key": str(uuid.uuid4()), "Content-Type": "application/json"},
        content="{mal json",
    )
    check("JSON mal formado", "400/422", str(r.status_code), r.status_code in (400, 422))
    r = c.get(B + "/api/v1/availability", headers=p1, params={"desde": "x", "hasta": "y"})
    check("Parámetros inválidos", "422", str(r.status_code), r.status_code in (400, 422))

    # SOAP real: orden inexistente -> Fault 403; XXE -> 400.
    env = (
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" '
        'xmlns:lab="urn:medicalbooking:laboratory:v1"><soap:Body><lab:GetLaboratoryResultStatus>'
        f"<lab:orderId>{uuid.uuid4()}</lab:orderId></lab:GetLaboratoryResultStatus></soap:Body></soap:Envelope>"
    )
    s1 = c.post(B + "/soap/laboratory", headers={**p1, "Content-Type": "text/xml"}, content=env)
    check(
        "SOAP: orden ajena o inexistente",
        "403 SOAP Fault",
        str(s1.status_code),
        s1.status_code == 403,
    )
    xxe = (
        '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>'
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>&e;</soap:Body></soap:Envelope>'
    )
    s2 = c.post(B + "/soap/laboratory", headers={**p1, "Content-Type": "text/xml"}, content=xxe)
    check(
        "SOAP: XML con DOCTYPE/entidad externa (XXE)",
        "400 SOAP Fault",
        str(s2.status_code),
        s2.status_code == 400,
    )

    # Bloqueo tras 5 contraseñas incorrectas (cuenta de prueba local). Se espera a que se vacíe el
    # límite de Nginx (5 inicios de sesión por minuto) para que no interfiera.
    import time

    time.sleep(70)
    codes = [
        c.post(
            B + "/api/v1/auth/login", json={"email": "laboratorista1@test.com", "password": "mala"}
        ).status_code
        for _ in range(5)
    ]
    ok_after = c.post(
        B + "/api/v1/auth/login", json={"email": "laboratorista1@test.com", "password": "Password1"}
    )
    check(
        "5 contraseñas incorrectas y luego la correcta",
        "cuenta bloqueada (401 genérico)",
        f"{codes} -> {ok_after.status_code}",
        ok_after.status_code == 401,
    )
    out = ROOT / "docs/experiments/resultados/p10"
    out.mkdir(parents=True, exist_ok=True)
    (out / "roles_local.json").write_text(
        json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out / "soap_intercambio_local.txt").write_text(
        "=== PETICIÓN ===\n"
        + env
        + "\n\n=== RESPUESTA "
        + str(s1.status_code)
        + " ===\n"
        + s1.text
        + "\n\n=== PETICIÓN XXE ===\n"
        + xxe
        + "\n\n=== RESPUESTA "
        + str(s2.status_code)
        + " ===\n"
        + s2.text,
        encoding="utf-8",
    )
    print(sum(x["cumple"] for x in checks), "de", len(checks))


if __name__ == "__main__":
    main()
