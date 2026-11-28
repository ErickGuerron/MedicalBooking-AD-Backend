"""Gráficos de los resultados experimentales (lee docs/experiments/resultados, escribe .../graficos)."""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[2]
RES = ROOT / "docs/experiments/resultados"
OUT = ROOT / "docs/experiments/graficos"
OUT.mkdir(parents=True, exist_ok=True)
plt.rcParams.update(
    {
        "font.family": "Arial",
        "font.size": 10,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "grid.alpha": 0.3,
    }
)
C1, C4 = "#E57373", "#1E88E5"

# Pruebas 1 y 2
res = json.loads((RES / "p01_p02/resumen.json").read_text(encoding="utf-8"))
one = [r for r in res if r["configuracion"] == "1_api"]
four = [r for r in res if r["configuracion"] == "4_apis"]
vus = [r["usuarios_virtuales"] for r in one]
fig, axs = plt.subplots(1, 2, figsize=(11, 4.2), dpi=160)
axs[0].plot(vus, [r["req_por_s"] for r in one], "o-", color=C1, label="1 API")
axs[0].plot(vus, [r["req_por_s"] for r in four], "s-", color=C4, label="4 APIs")
axs[0].set(
    title="Throughput", xlabel="Usuarios virtuales concurrentes", ylabel="Solicitudes por segundo"
)
axs[0].set_ylim(0)
axs[0].legend()
axs[1].plot(vus, [r["p95_ms"] for r in one], "o-", color=C1, label="1 API · p95")
axs[1].plot(vus, [r["p95_ms"] for r in four], "s-", color=C4, label="4 APIs · p95")
axs[1].plot(vus, [r["prom_ms"] for r in one], "o--", color=C1, alpha=0.5, label="1 API · promedio")
axs[1].plot(
    vus, [r["prom_ms"] for r in four], "s--", color=C4, alpha=0.5, label="4 APIs · promedio"
)
axs[1].set(title="Tiempo de respuesta", xlabel="Usuarios virtuales concurrentes", ylabel="ms")
axs[1].set_ylim(0)
axs[1].legend(fontsize=8)
fig.suptitle(
    "Pruebas 1 y 2: una API frente a cuatro APIs (GET /api/v1/services, 30 s por nivel)",
    fontweight="bold",
)
fig.tight_layout()
fig.savefig(OUT / "p01_p02_throughput_latencia.png", facecolor="white")
plt.close(fig)

# Distribución por réplica con 4 APIs
fig, ax = plt.subplots(figsize=(7, 3.6), dpi=160)
reps = ["api-1", "api-2", "api-3", "api-4"]
w = 0.15
for i, r in enumerate(four):
    ax.bar(
        [x + i * w for x in range(4)],
        [r["replicas"].get(k, 0) for k in reps],
        w,
        label=f"{r['usuarios_virtuales']} VU",
    )
ax.set_xticks([x + w * (len(four) - 1) / 2 for x in range(4)], reps)
ax.set(
    title="Solicitudes atendidas por réplica (4 APIs, round-robin de Nginx)", ylabel="Solicitudes"
)
ax.legend(fontsize=8, ncol=5, loc="lower center")
fig.tight_layout()
fig.savefig(OUT / "p02_distribucion_replicas.png", facecolor="white")
plt.close(fig)

# Prueba 3b
rondas = json.loads((RES / "p03b/rondas.json").read_text(encoding="utf-8"))
fig, ax = plt.subplots(figsize=(9, 3.8), dpi=160)
labels = [f"N={r['peticiones']}\nronda {r['ronda']}" for r in rondas]
ax.bar(labels, [r["conflictos_409"] for r in rondas], color="#FFB74D", label="409 Conflict")
ax.bar(
    labels,
    [r["creadas_201"] for r in rondas],
    bottom=[r["conflictos_409"] for r in rondas],
    color="#43A047",
    label="201 Created",
)
for i, r in enumerate(rondas):
    ax.text(i, r["peticiones"] + 1.5, f"{r['citas_activas_en_bd']} cita", ha="center", fontsize=8)
ax.set(
    title="Prueba 3(b): reservas simultáneas del mismo horario a través de 4 réplicas",
    ylabel="Respuestas",
)
ax.legend()
fig.tight_layout()
fig.savefig(OUT / "p03b_reserva_concurrente.png", facecolor="white")
plt.close(fig)

# Prueba 3a
r3a = json.loads((RES / "p03a/resultado.json").read_text(encoding="utf-8"))
fig, ax = plt.subplots(figsize=(6.5, 3.4), dpi=160)
ax.bar(
    ["Sin protección", "Con protección"],
    [x["promedio_citas_activas"] for x in r3a],
    color=["#E53935", "#43A047"],
)
for i, x in enumerate(r3a):
    ax.text(
        i,
        x["promedio_citas_activas"] + 0.3,
        f"{x['promedio_citas_activas']:.1f} citas/horario\n"
        f"{x['rondas_con_doble_reserva']}/{x['rondas']} rondas con doble reserva",
        ha="center",
        fontsize=8,
    )
ax.set(
    title="Prueba 3(a): 20 reservas simultáneas por ronda (30 rondas)",
    ylabel="Citas activas por horario",
)
ax.set_ylim(0, 25)
fig.tight_layout()
fig.savefig(OUT / "p03a_con_sin_proteccion.png", facecolor="white")
plt.close(fig)

# Prueba 4
rep = json.loads((RES / "p04/reporte.json").read_text(encoding="utf-8"))
ps = rep["por_segundo"]
fig, ax = plt.subplots(figsize=(10, 4), dpi=160)
secs = [p["segundo"] for p in ps]
bottom = [0] * len(ps)
colors = {"api-1": "#1E88E5", "api-2": "#E53935", "api-3": "#43A047", "api-4": "#FB8C00"}
for k, c in colors.items():
    vals = [p["replicas"].get(k, 0) for p in ps]
    ax.bar(secs, vals, bottom=bottom, color=c, width=1.0, label=k)
    bottom = [b + v for b, v in zip(bottom, vals, strict=False)]
ax.plot(secs, [p["fallos"] for p in ps], "k-", lw=1.5, label="fallidas")
for e in rep["eventos"]:
    ax.axvline(e["t_s"], color="black", ls="--", lw=1)
    ax.text(e["t_s"] + 0.5, max(bottom) * 0.95, e["evento"], fontsize=8)
ax.set(
    title="Prueba 4: caída y regreso de api-2 bajo carga (10 VU)",
    xlabel="Segundo",
    ylabel="Solicitudes por segundo",
)
ax.legend(ncol=5, fontsize=8, loc="lower right")
fig.tight_layout()
fig.savefig(OUT / "p04_caida_api.png", facecolor="white")
plt.close(fig)

# Azure: distribución
az = RES / "azure/balanceo.json"
if az.exists():
    b = json.loads(az.read_text(encoding="utf-8"))["distribucion"]
    fig, axs = plt.subplots(1, 2, figsize=(9, 3.4), dpi=160)
    axs[0].bar(list(b["por_vm"]), list(b["por_vm"].values()), color=["#1E88E5", "#43A047"])
    axs[0].set(title="Por máquina virtual (Azure LB)", ylabel="Solicitudes")
    axs[1].bar(
        list(b["por_vm_y_api"]),
        list(b["por_vm_y_api"].values()),
        color=["#1E88E5", "#64B5F6", "#43A047", "#81C784"],
    )
    axs[1].set(title="Por réplica (Nginx en cada VM)")
    axs[1].tick_params(axis="x", labelsize=7)
    fig.suptitle(
        f"Distribución en Azure: {b['peticiones']} conexiones nuevas a /health/live",
        fontweight="bold",
    )
    fig.tight_layout()
    fig.savefig(OUT / "azure_distribucion.png", facecolor="white")
    plt.close(fig)
print("ok")
