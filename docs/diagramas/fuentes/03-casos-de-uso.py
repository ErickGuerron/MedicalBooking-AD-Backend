"""Diagrama de casos de uso (estilo UML) con coordenadas explícitas.

python docs/diagramas/fuentes/03-casos-de-uso.py docs/diagramas/png/03-casos-de-uso.png
"""

import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Ellipse, FancyBboxPatch

fig, ax = plt.subplots(figsize=(15, 13), dpi=170)
ax.set_xlim(0, 15)
ax.set_ylim(0, 13)
ax.axis("off")
F = "Arial"


def actor(x, y, name):
    ax.add_patch(plt.Circle((x, y + 0.55), 0.15, fill=False, lw=1.5))
    ax.plot([x, x], [y + 0.4, y - 0.05], color="black", lw=1.5)
    ax.plot([x - 0.25, x + 0.25], [y + 0.25, y + 0.25], color="black", lw=1.5)
    ax.plot([x, x - 0.2], [y - 0.05, y - 0.4], color="black", lw=1.5)
    ax.plot([x, x + 0.2], [y - 0.05, y - 0.4], color="black", lw=1.5)
    ax.text(x, y - 0.6, name, ha="center", va="top", fontsize=10, fontweight="bold", family=F)
    return (x, y + 0.2)


def uc(x, y, text, w=3.45, h=0.62, fc="#E8EAF6"):
    ax.add_patch(Ellipse((x, y), w, h, fc=fc, ec="#3949AB", lw=1.2))
    ax.text(x, y, text, ha="center", va="center", fontsize=8.3, family=F)
    return (x, y, w)


def link(a, u, side):
    x, y, w = u
    ex = x - w / 2 if side == "left" else x + w / 2
    ax.plot([a[0] + (0.3 if side == "left" else -0.3), ex], [a[1], y], color="#455A64", lw=0.9)


def dep(u1, u2, label):
    ax.annotate(
        "",
        xy=(u2[0], u2[1] - 0.31),
        xytext=(u1[0], u1[1] + 0.31),
        arrowprops=dict(arrowstyle="-|>", ls="--", color="#6A1B9A", lw=1),
    )
    ax.text(
        (u1[0] + u2[0]) / 2 + 0.6,
        (u1[1] + u2[1]) / 2,
        label,
        fontsize=7.5,
        color="#6A1B9A",
        family=F,
    )


ax.text(
    7.5,
    12.75,
    "Diagrama de casos de uso de Medilo",
    ha="center",
    fontsize=15,
    fontweight="bold",
    family=F,
)
ax.add_patch(
    FancyBboxPatch(
        (2.2, 0.35),
        10.6,
        12.0,
        boxstyle="round,pad=0.02,rounding_size=0.15",
        fc="#FAFAFA",
        ec="#263238",
        lw=1.6,
    )
)
ax.text(7.5, 12.1, "Sistema Medilo", ha="center", fontsize=12, fontweight="bold", family=F)

L, R = 4.95, 10.05
pac = actor(0.9, 9.0, "Paciente\n(Portal Flutter)")
lab = actor(0.9, 2.6, "Laboratorista\n(Angular)")
med = actor(14.1, 9.6, "Médico tratante\n(Angular)")
adm = actor(14.1, 4.3, "Administrador\n(Angular)")
ext = actor(14.1, 1.3, "Sistema externo\n(cliente SOAP)")

cu02 = uc(7.5, 11.45, "CU-02 Iniciar sesión / recuperar contraseña", w=4.6, fc="#FFF8E1")
p = [
    uc(L, 10.55, "CU-01 Registrarse y verificar correo"),
    uc(L, 9.8, "CU-03 Consultar disponibilidad"),
    uc(L, 9.05, "CU-04 Reservar cita"),
    uc(L, 8.3, "CU-05 Pagar cita (Stripe)"),
    uc(L, 7.55, "CU-06 Cancelar cita"),
    uc(L, 6.8, "CU-07 Consultar y descargar resultados"),
    uc(L, 6.05, "CU-08 Gestionar perfil e historia clínica"),
]
lb = [uc(L, 3.1, "CU-09 Confirmar orden"), uc(L, 2.3, "CU-10 Registrar resultados y subir PDF")]
m = [
    uc(R, 10.55, "CU-11 Declarar horario de atención"),
    uc(R, 9.8, "CU-12 Atender consulta y signos vitales"),
    uc(R, 9.05, "CU-13 Crear orden de laboratorio"),
    uc(R, 8.3, "CU-14 Revisar resultados y propuesta"),
    uc(R, 7.55, "CU-15 Registrar tratamiento y seguimiento"),
]
a = [
    uc(R, 5.9, "CU-16 Gestionar usuarios, roles y permisos"),
    uc(R, 5.15, "CU-17 Gestionar sedes, consultorios y catálogo"),
    uc(R, 4.4, "CU-18 Generar horarios semanales"),
    uc(R, 3.65, "CU-19 Aprobar cancelaciones fuera de plazo"),
    uc(R, 2.9, "CU-20 Consultar reportes y monitoreo"),
]
s = uc(R, 1.3, "CU-21 Consultar estado de orden por SOAP", fc="#E0F2F1")

for u in p:
    link(pac, u, "left")
for u in lb:
    link(lab, u, "left")
for u in m:
    link(med, u, "right")
link(med, p[4], "right")  # el médico también cancela citas (con límites)
for u in a:
    link(adm, u, "right")
link(ext, s, "right")
for act, side in ((pac, "left"), (lab, "left"), (med, "right"), (adm, "right")):
    x, y, w = cu02
    ax.plot(
        [act[0] + (0.3 if side == "left" else -0.3), x + (-w / 2 if side == "left" else w / 2)],
        [act[1] + 0.3, y],
        color="#BDBDBD",
        lw=0.8,
        ls=":",
    )
dep(p[2], p[1], "«include»")
ax.annotate(
    "",
    xy=(p[3][0] - 1.5, p[3][1]),
    xytext=(p[4][0] - 1.5, p[4][1]),
    arrowprops=dict(
        arrowstyle="-|>", ls="--", color="#6A1B9A", lw=1, connectionstyle="arc3,rad=-0.5"
    ),
)
ax.text(L - 2.55, 7.92, "«extend»\nreembolso", fontsize=7, color="#6A1B9A", family=F, ha="center")
dep(m[2], lb[0], "")
ax.text(
    7.8,
    5.6,
    "la orden creada (CU-13)\nla confirma el laboratorista (CU-09)",
    fontsize=7.5,
    color="#6A1B9A",
    family=F,
    ha="center",
)
for y, name in ((0.95, "Stripe"), (0.55, "Brevo")):
    pass
ax.text(
    7.5,
    0.55,
    "Actores secundarios: Stripe confirma los pagos por webhook (CU-05, CU-06) · "
    "Brevo entrega los correos (CU-01, CU-04, CU-05, CU-07)",
    ha="center",
    fontsize=8,
    family=F,
    style="italic",
    color="#455A64",
)
fig.savefig(sys.argv[1], bbox_inches="tight", facecolor="white")
