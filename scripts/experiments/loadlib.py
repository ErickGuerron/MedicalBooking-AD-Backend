"""Generador de carga mínimo para los experimentos del informe (asyncio + httpx).

Cada usuario virtual (VU) repite peticiones hasta que vence la duración. Por cada respuesta se
guarda el instante, el código HTTP, la latencia y la réplica que respondió (cabecera X-Replica-Id).
Con ``new_connection=True`` cada petición abre una conexión TCP nueva (``Connection: close``), que
es lo que permite al Azure Load Balancer repartir entre las dos VMs (afinidad de cinco tuplas).
"""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx
from target import checked_url


@dataclass
class Sample:
    t: float  # segundos desde el inicio de la prueba
    status: int  # 0 = error de red o timeout
    ms: float
    replica: str


@dataclass
class Result:
    name: str
    url: str
    vus: int
    duration_s: float
    samples: list[Sample] = field(default_factory=list)

    def summary(self) -> dict:
        lat = sorted(s.ms for s in self.samples)
        ok = [s for s in self.samples if 200 <= s.status < 300]
        codes = Counter(str(s.status) for s in self.samples)
        replicas = Counter(s.replica for s in self.samples if s.replica)
        n = len(self.samples)

        def pct(p: float) -> float:
            return round(lat[min(n - 1, int(p * n))], 1) if n else 0.0

        return {
            "prueba": self.name,
            "url": self.url,
            "usuarios_virtuales": self.vus,
            "duracion_s": round(self.duration_s, 1),
            "solicitudes": n,
            "req_por_s": round(n / self.duration_s, 1) if self.duration_s else 0,
            "exitosas_2xx": len(ok),
            "pct_exito": round(100 * len(ok) / n, 2) if n else 0,
            "prom_ms": round(statistics.fmean(lat), 1) if n else 0,
            "p50_ms": pct(0.50),
            "p95_ms": pct(0.95),
            "p99_ms": pct(0.99),
            "max_ms": round(lat[-1], 1) if n else 0,
            "codigos": dict(sorted(codes.items())),
            "replicas": dict(sorted(replicas.items())),
        }

    def save(self, folder: Path) -> dict:
        folder.mkdir(parents=True, exist_ok=True)
        summary = self.summary()
        (folder / f"{self.name}.summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        with (folder / f"{self.name}.samples.csv").open("w", encoding="utf-8") as fh:
            fh.write("t_s,status,ms,replica\n")
            for s in self.samples:
                fh.write(f"{s.t:.3f},{s.status},{s.ms:.1f},{s.replica}\n")
        return summary


async def _vu(
    client: httpx.AsyncClient,
    url: str,
    headers: dict,
    t0: float,
    deadline: float,
    out: list[Sample],
    think_s: float,
) -> None:
    while time.perf_counter() < deadline:
        start = time.perf_counter()
        try:
            r = await client.get(checked_url(url), headers=headers)  # NOSONAR(S8703)
            status, replica = r.status_code, r.headers.get("x-replica-id", "")
        except httpx.HTTPError:
            status, replica = 0, ""
        end = time.perf_counter()
        out.append(Sample(start - t0, status, (end - start) * 1000, replica))
        if think_s:
            await asyncio.sleep(think_s)


async def run_load(
    name: str,
    url: str,
    vus: int,
    duration_s: float,
    token: str | None = None,
    new_connection: bool = False,
    think_s: float = 0.0,
    verify: bool = True,
) -> Result:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if new_connection:
        headers["Connection"] = "close"
    limits = httpx.Limits(
        max_connections=vus, max_keepalive_connections=0 if new_connection else vus
    )
    samples: list[Sample] = []
    async with httpx.AsyncClient(timeout=30, limits=limits, verify=verify) as client:
        t0 = time.perf_counter()
        deadline = t0 + duration_s
        await asyncio.gather(
            *(_vu(client, url, headers, t0, deadline, samples, think_s) for _ in range(vus))
        )
        elapsed = time.perf_counter() - t0
    return Result(name, url, vus, elapsed, sorted(samples, key=lambda s: s.t))


def _worker(args: tuple) -> list[Sample]:
    name, url, vus, duration_s, token, new_connection, think_s, verify, start_at = args
    # Todos los procesos arrancan en el mismo instante de reloj, para que la carga sea simultánea.
    time.sleep(max(0.0, start_at - time.time()))
    res = asyncio.run(run_load(name, url, vus, duration_s, token, new_connection, think_s, verify))
    return res.samples


def run_load_mp(
    name: str,
    url: str,
    vus: int,
    duration_s: float,
    token: str | None = None,
    new_connection: bool = False,
    think_s: float = 0.0,
    verify: bool = True,
    processes: int = 8,
) -> Result:
    """Igual que run_load, pero reparte los VU entre varios procesos: un solo bucle asyncio de
    Python satura alrededor de 250-300 req/s y la medición reflejaría al cliente, no al servidor."""
    from concurrent.futures import ProcessPoolExecutor

    processes = max(1, min(processes, vus))
    share = [vus // processes + (1 if i < vus % processes else 0) for i in range(processes)]
    start_at = time.time() + 2.0
    jobs = [
        (name, url, n, duration_s, token, new_connection, think_s, verify, start_at) for n in share
    ]
    with ProcessPoolExecutor(max_workers=processes) as pool:
        parts = list(pool.map(_worker, jobs))
    samples = sorted((s for p in parts for s in p), key=lambda s: s.t)
    return Result(name, url, vus, duration_s, samples)


def login(base: str, email: str, password: str, verify: bool = True) -> str:
    r = httpx.post(  # NOSONAR(S8703)
        checked_url(f"{base}/api/v1/auth/login"),  # NOSONAR(S8703)
        json={"email": email, "password": password},
        timeout=30,
        verify=verify,
    )
    r.raise_for_status()
    return r.json()["access_token"]


def per_second(samples: list[Sample]) -> list[dict]:
    """Serie por segundo: solicitudes, éxitos, fallos y réplicas que atendieron."""
    buckets: dict[int, list[Sample]] = {}
    for s in samples:
        buckets.setdefault(int(s.t), []).append(s)
    rows = []
    for sec in sorted(buckets):
        b = buckets[sec]
        rows.append(
            {
                "segundo": sec,
                "solicitudes": len(b),
                "ok": sum(1 for s in b if 200 <= s.status < 300),
                "fallos": sum(1 for s in b if not 200 <= s.status < 300),
                "replicas": dict(Counter(s.replica for s in b if s.replica)),
            }
        )
    return rows


def asdict_samples(samples: list[Sample]) -> list[dict]:
    return [asdict(s) for s in samples]
