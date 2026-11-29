"""Prueba 4: se detiene una réplica (api-2) en plena carga y luego se vuelve a iniciar.

Línea de tiempo: carga constante durante --duracion s; en --caida s se ejecuta `docker stop` de la
réplica; en --regreso s se ejecuta `docker start`. Se registra cada respuesta con su réplica.

    python scripts/experiments/p04_caida_api.py
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import time
from pathlib import Path

from loadlib import login, per_second, run_load

ROOT = Path(__file__).resolve().parents[2]
BASE = "http://localhost:18080"


async def _docker(*args: str) -> None:
    """Run a docker command without blocking the event loop."""
    proc = await asyncio.create_subprocess_exec(
        "docker", *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
    )
    if await proc.wait() != 0:
        raise subprocess.CalledProcessError(proc.returncode, ["docker", *args])


async def scenario(args, token: str):
    container = "medicalbooking-local-replica-2-1"
    events = []

    async def chaos() -> None:
        t0 = time.perf_counter()
        await asyncio.sleep(args.caida)
        await _docker("stop", "-t", "0", container)
        events.append({"t_s": round(time.perf_counter() - t0, 1), "evento": "docker stop api-2"})
        await asyncio.sleep(args.regreso - args.caida)
        await _docker("start", container)
        events.append({"t_s": round(time.perf_counter() - t0, 1), "evento": "docker start api-2"})

    load = run_load("p04_caida_api", f"{BASE}/api/v1/services", args.vus, args.duracion, token)
    res, _ = await asyncio.gather(load, chaos())
    return res, events


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vus", type=int, default=10)
    ap.add_argument("--duracion", type=float, default=75)
    ap.add_argument("--caida", type=float, default=20)
    ap.add_argument("--regreso", type=float, default=45)
    ap.add_argument("--out", default="docs/experiments/resultados")
    args = ap.parse_args()
    env = dict(os.environ, EXP_NGINX_CONF="nginx-4-replicas.conf")
    subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            "compose.yaml",
            "-f",
            "scripts/experiments/compose.experiment.yaml",
            "up",
            "-d",
            "--force-recreate",
            "--no-deps",
            "balancer",
        ],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
    )
    time.sleep(3)
    token = login(BASE, "paciente1@test.com", "Password1")
    res, events = asyncio.run(scenario(args, token))
    out = ROOT / args.out / "p04"
    s = res.save(out)
    fases = {
        "antes": (0, args.caida),
        "durante": (args.caida, args.regreso),
        "despues": (args.regreso + 10, args.duracion),
    }  # 10 s para el healthcheck al volver
    por_fase = {}
    for fase, (a, b) in fases.items():
        sub = [x for x in res.samples if a <= x.t < b]
        ok = sum(1 for x in sub if 200 <= x.status < 300)
        reps: dict[str, int] = {}
        for x in sub:
            if x.replica:
                reps[x.replica] = reps.get(x.replica, 0) + 1
        por_fase[fase] = {
            "desde_s": a,
            "hasta_s": b,
            "solicitudes": len(sub),
            "ok": ok,
            "pct_exito": round(100 * ok / len(sub), 2) if sub else 0,
            "fallidas": len(sub) - ok,
            "replicas": dict(sorted(reps.items())),
        }
    reporte = {
        "resumen": s,
        "eventos": events,
        "fases": por_fase,
        "por_segundo": per_second(res.samples),
    }
    (out / "reporte.json").write_text(
        json.dumps(reporte, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({"eventos": events, "fases": por_fase}, ensure_ascii=False, indent=1))
    subprocess.run(
        ["docker", "compose", "up", "-d", "--force-recreate", "--no-deps", "balancer"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )


if __name__ == "__main__":
    main()
