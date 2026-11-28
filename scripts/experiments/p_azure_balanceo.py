"""Evidencia de balanceo en el despliegue de Azure (solo lecturas, no modifica nada).

1. Distribución: --conexiones peticiones a /health/live, cada una con conexión TCP nueva, para que el
   Azure Load Balancer (hash de cinco tuplas) elija VM y el Nginx de esa VM elija réplica.
2. Carga ligera: --vus usuarios durante --duracion s contra /health/ready (hace SELECT 1 en Azure SQL),
   con conexiones nuevas. Se mantiene por debajo del límite de Nginx (20 req/s por IP en cada VM).

    python scripts/experiments/p_azure_balanceo.py --base https://medilo-backend.duckdns.org
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter
from pathlib import Path

import httpx
from loadlib import per_second, run_load
from target import checked_base, checked_url

ROOT = Path(__file__).resolve().parents[2]


def distribucion(base: str, n: int) -> dict:
    maquinas, apis, pares = Counter(), Counter(), Counter()
    fallos = 0
    for _ in range(n):
        try:
            r = httpx.get(  # NOSONAR(S8703)
                checked_url(f"{base}/health/live"),  # NOSONAR(S8703)
                headers={"Connection": "close"},
                timeout=15,
            )
            j = r.json()
            maquinas[j["machine"]] += 1
            apis[j["api"]] += 1
            pares[f"{j['machine']}/{j['api']}"] += 1
        except (httpx.HTTPError, ValueError, KeyError):
            fallos += 1
    return {
        "peticiones": n,
        "fallos": fallos,
        "por_vm": dict(sorted(maquinas.items())),
        "por_api": dict(sorted(apis.items())),
        "por_vm_y_api": dict(sorted(pares.items())),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", type=checked_base, default="https://medilo-backend.duckdns.org")
    ap.add_argument("--conexiones", type=int, default=100)
    ap.add_argument("--vus", type=int, default=4)
    ap.add_argument("--duracion", type=float, default=60)
    ap.add_argument("--out", default="docs/experiments/resultados")
    args = ap.parse_args()
    out = ROOT / args.out / "azure"
    out.mkdir(parents=True, exist_ok=True)
    dist = distribucion(args.base, args.conexiones)
    print(json.dumps(dist, ensure_ascii=False))
    res = asyncio.run(
        run_load(
            "azure_ready",
            f"{args.base}/health/ready",
            args.vus,
            args.duracion,
            new_connection=True,
            think_s=0.25,
        )
    )
    s = res.save(out)
    print(json.dumps(s, ensure_ascii=False))
    (out / "balanceo.json").write_text(
        json.dumps(
            {"distribucion": dist, "carga": s, "por_segundo": per_second(res.samples)},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
