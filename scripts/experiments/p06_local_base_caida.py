"""Prueba 6 (local): la base principal deja de ser alcanzable y luego vuelve.

Requiere el entorno con proxy (compose.sqlproxy.yaml). Se prueban las mismas peticiones en tres
fases: base disponible, proxy detenido (equivale a bloquear el firewall de Azure SQL) y proxy
reiniciado. Se mide además el tiempo hasta que /health/ready vuelve a 200.

    python scripts/experiments/p06_local_base_caida.py
"""

from __future__ import annotations

import json
import subprocess
import time
import uuid
from pathlib import Path

import httpx

httpx = httpx.Client(timeout=120)  # el driver ODBC espera su propio timeout de conexión

ROOT = Path(__file__).resolve().parents[2]
B = "http://localhost:18080"
PROXY = "medicalbooking-local-sqlproxy-1"


def probe(fase: str, headers: dict) -> list[dict]:
    calls = [
        ("GET /health/live", lambda: httpx.get(B + "/health/live")),
        ("GET /health/ready", lambda: httpx.get(B + "/health/ready")),
        (
            "POST /api/v1/auth/login",
            lambda: httpx.post(
                B + "/api/v1/auth/login", json={"email": "nadie@example.invalid", "password": "x"}
            ),
        ),
        (
            "GET /api/v1/appointments (lectura)",
            lambda: httpx.get(B + "/api/v1/appointments", headers=headers),
        ),
        (
            "POST /api/v1/appointments (escritura)",
            lambda: httpx.post(
                B + "/api/v1/appointments",
                headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
                json={"horario_id": str(uuid.uuid4()), "servicio_id": str(uuid.uuid4())},
            ),
        ),
        (
            "GET /api/v1/me/resultados-contingencia",
            lambda: httpx.get(B + "/api/v1/me/resultados-contingencia", headers=headers),
        ),
    ]
    rows = []
    for name, fn in calls:
        t0 = time.perf_counter()
        r = fn()
        ms = round((time.perf_counter() - t0) * 1000)
        try:
            j = r.json()
            body = {k: j[k] for k in ("status", "code", "detail", "checks", "fuente") if k in j}
        except ValueError:
            body = r.text[:120]
        rows.append(
            {
                "fase": fase,
                "peticion": name,
                "http": r.status_code,
                "cuerpo": body,
                "replica": r.headers.get("x-replica-id", ""),
                "ms": ms,
            }
        )
    return rows


def main() -> None:
    tok = httpx.post(
        B + "/api/v1/auth/login", json={"email": "paciente1@test.com", "password": "Password1"}
    ).json()["access_token"]
    h = {"Authorization": "Bearer " + tok}
    rows = probe("1. Base principal disponible", h)
    subprocess.run(["docker", "stop", "-t", "0", PROXY], check=True, capture_output=True)
    time.sleep(2)
    rows += probe("2. Base principal inalcanzable", h)
    subprocess.run(["docker", "start", PROXY], check=True, capture_output=True)
    t = time.time()
    recovery = None
    for _ in range(120):
        if httpx.get(B + "/health/ready").status_code == 200:
            recovery = round(time.time() - t, 1)
            break
        time.sleep(0.5)
    rows += probe("3. Base principal restaurada", h)
    out = ROOT / "docs/experiments/resultados/p06_local"
    out.mkdir(parents=True, exist_ok=True)
    (out / "resultado.json").write_text(
        json.dumps({"filas": rows, "recuperacion_ready_s": recovery}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    for r in rows:
        print(json.dumps(r, ensure_ascii=False))
    print("recuperacion_ready_s", recovery)


if __name__ == "__main__":
    main()
