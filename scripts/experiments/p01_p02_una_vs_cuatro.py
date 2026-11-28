"""Pruebas 1 y 2: rendimiento con una réplica frente a cuatro réplicas (entorno local).

Para cada configuración se cambia el balanceador local (compose.experiment.yaml) y se aplica la
misma carga escalonada contra GET /api/v1/services (consulta a SQL Server con JWT válido).

    python scripts/experiments/p01_p02_una_vs_cuatro.py --out docs/experiments/resultados
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import time
from pathlib import Path

from loadlib import login, run_load, run_load_mp

ROOT = Path(__file__).resolve().parents[2]
BASE = "http://localhost:18080"
COMPOSE = [
    "docker",
    "compose",
    "-f",
    "compose.yaml",
    "-f",
    "scripts/experiments/compose.experiment.yaml",
]


def compose(*args: str, conf: str) -> None:
    env = dict(os.environ, EXP_NGINX_CONF=conf)
    subprocess.run([*COMPOSE, *args], cwd=ROOT, env=env, check=True, capture_output=True)


def wait_ready() -> None:
    import httpx

    for _ in range(60):
        try:
            if httpx.get(f"{BASE}/health/ready", timeout=3).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise SystemExit("el balanceador no respondió")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="docs/experiments/resultados")
    ap.add_argument("--duracion", type=float, default=30)
    ap.add_argument("--niveles", default="10,25,50,100")
    ap.add_argument("--procesos", type=int, default=8, help="procesos del generador de carga")
    args = ap.parse_args()
    out = ROOT / args.out / "p01_p02"
    niveles = [int(x) for x in args.niveles.split(",")]
    resumen = []
    for etiqueta, conf, replicas in (
        ("1_api", "nginx-1-replica.conf", ["replica-1"]),
        ("4_apis", "nginx-4-replicas.conf", ["replica-1", "replica-2", "replica-3", "replica-4"]),
    ):
        # Solo quedan encendidas las réplicas de la configuración que se mide.
        apagar = [
            r for r in ("replica-1", "replica-2", "replica-3", "replica-4") if r not in replicas
        ]
        compose("up", "-d", *replicas, conf=conf)
        if apagar:
            compose("stop", *apagar, conf=conf)
        compose("up", "-d", "--force-recreate", "--no-deps", "balancer", conf=conf)
        wait_ready()
        token = login(BASE, "paciente1@test.com", "Password1")
        # Calentamiento: no se mide.
        asyncio.run(run_load("warmup", f"{BASE}/api/v1/services", 5, 5, token))
        for vus in niveles:
            res = run_load_mp(
                f"{etiqueta}_{vus}vu",
                f"{BASE}/api/v1/services",
                vus,
                args.duracion,
                token,
                processes=args.procesos,
            )
            s = res.save(out)
            s["configuracion"] = etiqueta
            resumen.append(s)
            print(
                json.dumps(
                    {
                        k: s[k]
                        for k in (
                            "prueba",
                            "req_por_s",
                            "prom_ms",
                            "p95_ms",
                            "pct_exito",
                            "codigos",
                            "replicas",
                        )
                    }
                )
            )
            time.sleep(5)
    # Se deja el entorno como estaba: cuatro réplicas y el balanceador original.
    compose(
        "up", "-d", "replica-1", "replica-2", "replica-3", "replica-4", conf="nginx-4-replicas.conf"
    )
    subprocess.run(
        ["docker", "compose", "up", "-d", "--force-recreate", "--no-deps", "balancer"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    (out / "resumen.json").write_text(
        json.dumps(resumen, ensure_ascii=False, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
