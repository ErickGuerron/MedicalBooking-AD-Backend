"""Diagrama de arquitectura distribuida dibujado con coordenadas explícitas."""

import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

C_CLIENT, C_EDGE, C_VM, C_API, C_DATA, C_EXT, C_CRON = (
    "#E3F2FD",
    "#FFF3E0",
    "#F1F8E9",
    "#C8E6C9",
    "#EDE7F6",
    "#FCE4EC",
    "#FFFDE7",
)
fig, ax = plt.subplots(figsize=(16, 11.5), dpi=180)
ax.set_xlim(0, 16)
ax.set_ylim(0, 11.5)
ax.axis("off")


def box(
    x,
    y,
    w,
    h,
    text,
    fc,
    fs=9,
    bold=False,
    ec="#455A64",
    lw=1.2,
    style="round,pad=0.02,rounding_size=0.12",
    va="center",
    dy=0,
):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle=style, fc=fc, ec=ec, lw=lw))
    ty = y + h / 2 + dy if va == "center" else y + h - 0.22
    ax.text(
        x + w / 2,
        ty,
        text,
        ha="center",
        va="center" if va == "center" else "top",
        fontsize=fs,
        fontweight="bold" if bold else "normal",
        family="Arial",
        wrap=True,
    )


def db(x, y, w, h, text, fc):
    from matplotlib.patches import Ellipse, Rectangle

    ax.add_patch(Rectangle((x, y), w, h, fc=fc, ec="#455A64", lw=1.2))
    ax.add_patch(Ellipse((x + w / 2, y), w, 0.35, fc=fc, ec="#455A64", lw=1.2))
    ax.add_patch(Ellipse((x + w / 2, y + h), w, 0.35, fc=fc, ec="#455A64", lw=1.2))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=9, family="Arial")


def arrow(
    x1, y1, x2, y2, label="", color="#37474F", ls="-", lw=1.4, lx=0, ly=0, fs=8, both=False, rad=0.0
):
    ax.annotate(
        "",
        xy=(x2, y2),
        xytext=(x1, y1),
        arrowprops=dict(
            arrowstyle="<|-|>" if both else "-|>",
            color=color,
            lw=lw,
            ls=ls,
            shrinkA=2,
            shrinkB=2,
            connectionstyle=f"arc3,rad={rad}",
        ),
    )
    if label:
        ax.text(
            (x1 + x2) / 2 + lx,
            (y1 + y2) / 2 + ly,
            label,
            fontsize=fs,
            ha="center",
            va="center",
            family="Arial",
            color=color,
            bbox=dict(fc="white", ec="none", pad=1.2, alpha=0.9),
        )


ax.text(
    8,
    11.25,
    "Arquitectura distribuida de Medilo sobre Microsoft Azure",
    ha="center",
    fontsize=15,
    fontweight="bold",
    family="Arial",
)

# Clientes
box(2.2, 9.55, 11.6, 1.35, "", C_CLIENT, ec="#1E88E5", va="top")
ax.text(
    2.4,
    10.75,
    "Clientes (navegador web)",
    fontsize=10,
    fontweight="bold",
    family="Arial",
    va="center",
)
box(2.6, 9.7, 3.3, 0.8, "Portal Flutter Web\npacientes", "white")
box(6.35, 9.7, 3.3, 0.8, "Sistema Angular\nlaboratoristas · médicos · administradores", "white")
box(10.1, 9.7, 3.3, 0.8, "Cliente SOAP externo\n(consume el WSDL)", "white")

# Borde
box(
    5.4,
    8.45,
    5.2,
    0.75,
    "DuckDNS: medilo-backend.duckdns.org\nHTTPS · certificado Let's Encrypt (DNS-01)",
    C_EDGE,
)
box(
    5.0,
    7.15,
    6.0,
    0.9,
    "Azure Load Balancer (SKU Standard) · capa 4\nIP pública estática · reglas TCP 80 y 443\nsonda HTTP GET /health/live :80",
    C_EDGE,
    bold=False,
)
arrow(8, 9.55, 8, 9.22, "HTTPS (REST/JSON y SOAP/XML)", lx=1.9)
arrow(8, 8.45, 8, 8.07)

# VMs
for vx, name, a, b, cron in (
    (
        0.6,
        "MediloVM1 (Ubuntu + Docker Compose)",
        "api-1",
        "api-2",
        "cron VM1: despachador outbox, correos,\nwatermark, reconciliación, catálogo,\nrelease-deploy.sh --migrate",
    ),
    (
        8.6,
        "MediloVM2 (Ubuntu + Docker Compose)",
        "api-3",
        "api-4",
        "cron VM2: despachador outbox,\nrelease-deploy.sh",
    ),
):
    box(vx, 3.55, 6.8, 3.15, "", C_VM, ec="#43A047", va="top")
    ax.text(vx + 0.2, 6.5, name, fontsize=10, fontweight="bold", family="Arial", va="center")
    box(
        vx + 0.4,
        5.45,
        3.6,
        0.75,
        "Nginx 1.27 · capa 7 · round-robin\nTLS 1.2/1.3 · límite 20 req/s y login 5/min",
        "white",
    )
    box(vx + 0.25, 3.75, 1.85, 0.95, f"{a}\nGunicorn (2 workers)\n+ Flask", C_API)
    box(vx + 2.3, 3.75, 1.85, 0.95, f"{b}\nGunicorn (2 workers)\n+ Flask", C_API)
    box(vx + 4.35, 3.75, 2.3, 2.45, cron, C_CRON, fs=8)
    arrow(vx + 1.6, 5.45, vx + 1.18, 4.72)
    arrow(vx + 2.8, 5.45, vx + 3.22, 4.72)
arrow(6.4, 7.15, 2.8, 6.22, "VM sana", lx=-0.2, ly=0.15)
arrow(9.6, 7.15, 10.8, 6.22, "VM sana", lx=0.2, ly=0.15)

# Datos
db(
    5.9,
    0.55,
    4.2,
    1.5,
    "Azure SQL Database\nbase principal (lectura/escritura)\n75 tablas + eventos_outbox",
    C_DATA,
)
db(
    0.6,
    0.55,
    4.0,
    1.5,
    "Supabase (PostgreSQL)\nréplica de contingencia\nsolo lectura · RLS",
    C_DATA,
)
db(
    11.4,
    0.55,
    4.0,
    1.5,
    "MongoDB Atlas\nréplica documental · auditoría\nGridFS (PDF compartidos)",
    C_DATA,
)
arrow(2.6, 3.75, 7.0, 2.2, "transacciones (TLS)", lw=2.2, lx=-0.4, ly=0.25)
arrow(10.6, 3.75, 9.0, 2.2, "transacciones (TLS)", lw=2.2, lx=0.4, ly=0.25)
arrow(1.6, 3.75, 2.0, 2.2, "contingencia", ls="--", lx=-0.15)
arrow(12.0, 3.75, 12.8, 2.2, "auditoría / PDF", ls="--", lx=0.25)
arrow(6.0, 3.75, 3.9, 2.2, "proyección outbox", color="#6A1B9A", lx=0.1, ly=-0.1)
arrow(6.4, 3.75, 11.8, 2.25, "proyección outbox", color="#6A1B9A", lx=1.2, ly=-0.35, rad=0.08)
arrow(13.8, 3.75, 4.4, 2.15, "", color="#6A1B9A", rad=0.0)
arrow(14.2, 3.75, 13.6, 2.2, "", color="#6A1B9A")

# Externos
box(14.15, 7.95, 1.75, 0.6, "Stripe\n(modo de prueba)", C_EXT, fs=8)
box(14.15, 7.15, 1.75, 0.6, "Brevo\n(correo)", C_EXT, fs=8)
box(0.2, 7.6, 2.0, 0.7, "Docker Hub\nimagen X.Y.Z", C_EXT, fs=8)
arrow(14.15, 8.3, 11.0, 7.7, "webhook firmado", color="#AD1457", lx=0.3, ly=0.18)
arrow(12.0, 6.7, 14.6, 7.95, "checkout / reembolsos", color="#AD1457", lx=0.3, ly=-0.12, both=False)
arrow(6.5, 6.0, 14.15, 7.3, "correos", color="#AD1457", lx=-2.5, ly=0.45, rad=-0.12)
arrow(1.2, 7.6, 1.2, 6.72, "pull", color="#AD1457", ls=":", lx=0.3)
arrow(
    2.2,
    7.85,
    10.0,
    6.72,
    "pull (release-deploy)",
    color="#AD1457",
    ls=":",
    lx=-1.6,
    ly=0.35,
    rad=-0.05,
)

ax.text(
    8,
    0.12,
    "Las cuatro réplicas son idénticas y sin estado (JWT); la coordinación ocurre en Azure SQL. "
    "Líneas continuas: tráfico síncrono · discontinuas: lecturas de respaldo · moradas: replicación asíncrona.",
    ha="center",
    fontsize=8.5,
    family="Arial",
    style="italic",
    color="#455A64",
)
fig.savefig(sys.argv[1], bbox_inches="tight", facecolor="white")
