"""Prueba 3(b): N reservas simultáneas del MISMO horario a través del balanceador.

Las peticiones salen a la vez (barrera asyncio) y Nginx las reparte entre las réplicas, así que
compiten procesos distintos. Cada petición usa su propia Idempotency-Key. Se espera exactamente un
201 y N-1 409 por ronda, y una sola cita activa por horario en la base de datos.

    python scripts/experiments/p03b_reserva_concurrente.py --base http://localhost:18080
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from loadlib import login
from target import checked_base, checked_url

ROOT = Path(__file__).resolve().parents[2]


async def one_round(base: str, tokens: list[str], horario: str, servicio: str, n: int) -> dict:
    barrier = asyncio.Event()
    results: list[tuple[int, float, str]] = []
    limits = httpx.Limits(max_connections=n, max_keepalive_connections=0)
    async with httpx.AsyncClient(timeout=60, limits=limits) as client:

        async def attempt(i: int) -> None:
            headers = {
                "Authorization": f"Bearer {tokens[i % len(tokens)]}",
                "Idempotency-Key": str(uuid.uuid4()),
                "Connection": "close",
            }
            await barrier.wait()
            t = time.perf_counter()
            try:
                r = await client.post(  # NOSONAR(S8703)
                    checked_url(f"{base}/api/v1/appointments"),  # NOSONAR(S8703)
                    headers=headers,
                    json={"horario_id": horario, "servicio_id": servicio},
                )
                results.append(
                    (
                        r.status_code,
                        (time.perf_counter() - t) * 1000,
                        r.headers.get("x-replica-id", ""),
                    )
                )
            except httpx.HTTPError:
                results.append((0, (time.perf_counter() - t) * 1000, ""))

        tasks = [asyncio.create_task(attempt(i)) for i in range(n)]
        await asyncio.sleep(0.5)  # todas las tareas listas antes de soltar la barrera
        barrier.set()
        await asyncio.gather(*tasks)
    lat = sorted(r[1] for r in results)
    codes = Counter(str(r[0]) for r in results)
    return {
        "horario_id": horario,
        "peticiones": n,
        "creadas_201": codes.get("201", 0),
        "conflictos_409": codes.get("409", 0),
        "errores_5xx": sum(v for k, v in codes.items() if k.startswith("5")),
        "otros": {
            k: v for k, v in codes.items() if k not in ("201", "409") and not k.startswith("5")
        },
        "prom_ms": round(sum(lat) / len(lat), 1),
        "p95_ms": round(lat[min(len(lat) - 1, int(0.95 * len(lat)))], 1),
        "replicas": dict(Counter(r[2] for r in results if r[2])),
    }


def active_count(horario: str) -> int:
    """Citas activas del horario, leídas directamente en SQL Server (credenciales del .env local)."""
    import pyodbc

    env = dict(
        line.split("=", 1)
        for line in (ROOT / ".env").read_text().splitlines()
        if "=" in line and not line.startswith("#")
    )
    cn = pyodbc.connect(
        "DRIVER={ODBC Driver 18 for SQL Server};SERVER=127.0.0.1,"
        + env["SQLSERVER_PORT"]
        + ";DATABASE="
        + env["SQLSERVER_DATABASE"]
        + ";UID="
        + env["SQLSERVER_USERNAME"]
        + ";PWD="
        + env["SQLSERVER_PASSWORD"]
        + ";TrustServerCertificate=yes"
    )
    n = cn.execute(
        "SELECT COUNT(*) FROM citas WHERE horario_id = ? AND estado IN "
        "('PENDIENTE_PAGO','CONFIRMADA')",
        horario,
    ).fetchone()[0]
    cn.close()
    return int(n)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", type=checked_base, default="http://localhost:18080")
    ap.add_argument("--niveles", default="20,50,100")
    ap.add_argument("--rondas", type=int, default=3)
    ap.add_argument("--out", default="docs/experiments/resultados")
    args = ap.parse_args()
    tokens = [
        login(args.base, "paciente1@test.com", "Password1"),
        login(args.base, "paciente2@test.com", "Password1"),
    ]
    h = {"Authorization": f"Bearer {tokens[0]}"}
    servicio = httpx.get(  # NOSONAR(S8703)
        checked_url(f"{args.base}/api/v1/services"),
        headers=h,  # NOSONAR(S8703)
    ).json()["items"][0]["id"]
    now = datetime.now(UTC)
    slots = httpx.get(  # NOSONAR(S8703)
        checked_url(f"{args.base}/api/v1/availability"),  # NOSONAR(S8703)
        headers=h,
        params={
            "desde": (now + timedelta(hours=2)).isoformat(),
            "hasta": (now + timedelta(days=7)).isoformat(),
        },
    ).json()["items"]
    rondas = []
    for n in [int(x) for x in args.niveles.split(",")]:
        for r in range(1, args.rondas + 1):
            slot = slots.pop(0)["horario_id"]
            res = asyncio.run(one_round(args.base, tokens, slot, servicio, n))
            res["ronda"] = r
            res["citas_activas_en_bd"] = active_count(slot)
            res["una_sola_cita"] = res["citas_activas_en_bd"] == 1 and res["creadas_201"] == 1
            rondas.append(res)
            print(json.dumps(res, ensure_ascii=False))
    out = ROOT / args.out / "p03b"
    out.mkdir(parents=True, exist_ok=True)
    (out / "rondas.json").write_text(
        json.dumps(rondas, ensure_ascii=False, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
