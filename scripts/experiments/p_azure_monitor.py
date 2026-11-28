"""Monitor de disponibilidad para las pruebas de fallos en Azure (pruebas 4, 5, 6 y 7).

Mientras corre, una persona del equipo provoca el fallo (detener una réplica, detener una VM o
bloquear Azure SQL en el firewall) y luego lo revierte. El monitor registra cada segundo:

* GET /health/live con conexiones nuevas (qué VM y qué API respondió, y si hubo fallos).
* GET /health/ready (si la base principal está disponible: 200 / 503).
* cada 15 s, POST /api/v1/auth/login con un correo inexistente: con Azure SQL disponible responde
  401; sin Azure SQL debe responder 503 READ_ONLY_MODE. No bloquea cuentas reales y respeta el
  límite de Nginx (5 por minuto).

    python scripts/experiments/p_azure_monitor.py --nombre p05_caida_vm --duracion 300
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx
from target import checked_base, checked_url

ROOT = Path(__file__).resolve().parents[2]


async def live_vu(client, base, t0, deadline, out):
    while time.perf_counter() < deadline:
        s = time.perf_counter()
        try:
            r = await client.get(  # NOSONAR(S8703)
                checked_url(f"{base}/health/live"),  # NOSONAR(S8703)
                headers={"Connection": "close"},
            )
            j = r.json() if r.status_code == 200 else {}
            out.append(
                {
                    "t": s - t0,
                    "tipo": "live",
                    "status": r.status_code,
                    "vm": j.get("machine", ""),
                    "api": j.get("api", ""),
                    "ms": (time.perf_counter() - s) * 1000,
                }
            )
        except (httpx.HTTPError, ValueError):
            out.append(
                {
                    "t": s - t0,
                    "tipo": "live",
                    "status": 0,
                    "vm": "",
                    "api": "",
                    "ms": (time.perf_counter() - s) * 1000,
                }
            )
        await asyncio.sleep(0.25)


async def ready_loop(client, base, t0, deadline, out):
    while time.perf_counter() < deadline:
        s = time.perf_counter()
        try:
            r = await client.get(  # NOSONAR(S8703)
                checked_url(f"{base}/health/ready"),
                headers={"Connection": "close"},  # NOSONAR(S8703)
            )
            out.append(
                {
                    "t": s - t0,
                    "tipo": "ready",
                    "status": r.status_code,
                    "vm": "",
                    "api": r.headers.get("x-replica-id", ""),
                    "ms": (time.perf_counter() - s) * 1000,
                }
            )
        except httpx.HTTPError:
            out.append({"t": s - t0, "tipo": "ready", "status": 0, "vm": "", "api": "", "ms": 0})
        await asyncio.sleep(1)


async def login_loop(client, base, t0, deadline, out):
    while time.perf_counter() < deadline:
        s = time.perf_counter()
        try:
            r = await client.post(  # NOSONAR(S8703)
                checked_url(f"{base}/api/v1/auth/login"),  # NOSONAR(S8703)
                json={"email": f"monitor-{uuid.uuid4().hex[:8]}@example.invalid", "password": "x"},
            )
            code = ""
            if "json" in r.headers.get("content-type", ""):
                code = r.json().get("code", "") or r.json().get("title", "")
            out.append(
                {
                    "t": s - t0,
                    "tipo": "escritura_login",
                    "status": r.status_code,
                    "vm": "",
                    "api": r.headers.get("x-replica-id", ""),
                    "codigo": code,
                    "ms": (time.perf_counter() - s) * 1000,
                }
            )
        except (httpx.HTTPError, ValueError):
            out.append(
                {"t": s - t0, "tipo": "escritura_login", "status": 0, "vm": "", "api": "", "ms": 0}
            )
        await asyncio.sleep(15)


async def main_async(args):
    out: list[dict] = []
    limits = httpx.Limits(max_keepalive_connections=0)
    async with httpx.AsyncClient(timeout=10, limits=limits) as client:
        t0 = time.perf_counter()
        deadline = t0 + args.duracion
        started = datetime.now(UTC).isoformat()
        tasks = [live_vu(client, args.base, t0, deadline, out) for _ in range(args.vus)]
        tasks += [
            ready_loop(client, args.base, t0, deadline, out),
            login_loop(client, args.base, t0, deadline, out),
        ]
        await asyncio.gather(*tasks)
    return started, out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", type=checked_base, default="https://medilo-backend.duckdns.org")
    ap.add_argument("--nombre", required=True)
    ap.add_argument("--duracion", type=float, default=300)
    ap.add_argument("--vus", type=int, default=4)
    ap.add_argument("--out", default="docs/experiments/resultados")
    args = ap.parse_args()
    started, out = asyncio.run(main_async(args))
    out.sort(key=lambda x: x["t"])
    seconds: dict[int, list[dict]] = {}
    for x in out:
        seconds.setdefault(int(x["t"]), []).append(x)
    timeline = []
    for sec in sorted(seconds):
        live = [x for x in seconds[sec] if x["tipo"] == "live"]
        ready = [x["status"] for x in seconds[sec] if x["tipo"] == "ready"]
        login = [
            (x["status"], x.get("codigo", ""))
            for x in seconds[sec]
            if x["tipo"] == "escritura_login"
        ]
        timeline.append(
            {
                "s": sec,
                "live_ok": sum(1 for x in live if x["status"] == 200),
                "live_fallos": sum(1 for x in live if x["status"] != 200),
                "vms": dict(Counter(x["vm"] for x in live if x["vm"])),
                "apis": dict(Counter(x["api"] for x in live if x["api"])),
                "ready": ready,
                "login": login,
            }
        )
    live = [x for x in out if x["tipo"] == "live"]
    resumen = {
        "inicio_utc": started,
        "duracion_s": args.duracion,
        "live_total": len(live),
        "live_ok": sum(1 for x in live if x["status"] == 200),
        "live_fallos": sum(1 for x in live if x["status"] != 200),
        "por_vm": dict(Counter(x["vm"] for x in live if x["vm"])),
        "por_api": dict(Counter(x["api"] for x in live if x["api"])),
        "ready": dict(Counter(str(x["status"]) for x in out if x["tipo"] == "ready")),
        "login": dict(
            Counter(
                f"{x['status']} {x.get('codigo', '')}".strip()
                for x in out
                if x["tipo"] == "escritura_login"
            )
        ),
    }
    folder = ROOT / args.out / "azure"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{args.nombre}.json").write_text(
        json.dumps(
            {"resumen": resumen, "linea_de_tiempo": timeline, "muestras": out},
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    print(json.dumps(resumen, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
