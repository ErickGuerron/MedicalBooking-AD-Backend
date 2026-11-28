"""Prueba 3(a): reserva simultánea con y sin protección, sobre una base propia del experimento.

Cada ronda: N hilos con conexiones independientes intentan reservar el mismo horario a la vez
(barrera) y esperan --proceso-ms entre la lectura y la escritura, como haría una aplicación.

* sin_proteccion: SELECT del estado; si está DISPONIBLE, INSERT de la cita y UPDATE del horario,
  cada sentencia en su propia transacción y sin índice único (patrón check-then-act).
* con_proteccion: el mecanismo de Medilo: UPDATE ... WHERE estado='DISPONIBLE' (rowcount) dentro
  de una transacción, más el índice único filtrado UX_citas_horario_activa.

    python scripts/experiments/p03a_con_sin_proteccion.py --conn "<cadena ODBC>"
"""

from __future__ import annotations

import argparse
import json
import threading
import time
import uuid
from pathlib import Path

import pyodbc

ROOT = Path(__file__).resolve().parents[2]
DDL = """
IF OBJECT_ID('dbo.exp_citas') IS NOT NULL DROP TABLE dbo.exp_citas;
IF OBJECT_ID('dbo.exp_horarios') IS NOT NULL DROP TABLE dbo.exp_horarios;
CREATE TABLE dbo.exp_horarios (id uniqueidentifier PRIMARY KEY, estado varchar(20) NOT NULL);
CREATE TABLE dbo.exp_citas (id uniqueidentifier PRIMARY KEY, horario_id uniqueidentifier NOT NULL,
    estado varchar(25) NOT NULL);
"""
INDEX = (
    "CREATE UNIQUE INDEX UX_exp_citas_horario_activa ON dbo.exp_citas (horario_id) "
    "WHERE estado IN ('PENDIENTE_PAGO','CONFIRMADA');"
)


def sin_proteccion(
    conn_str: str, horario: str, barrier: threading.Barrier, pausa: float, out: list
):
    cn = pyodbc.connect(conn_str, autocommit=True)
    barrier.wait()
    try:
        estado = cn.execute("SELECT estado FROM dbo.exp_horarios WHERE id=?", horario).fetchone()[0]
        if estado == "DISPONIBLE":
            time.sleep(pausa)
            cn.execute(
                "INSERT INTO dbo.exp_citas VALUES (?,?,'PENDIENTE_PAGO')",
                str(uuid.uuid4()),
                horario,
            )
            cn.execute("UPDATE dbo.exp_horarios SET estado='RESERVADO' WHERE id=?", horario)
            out.append("ok")
        else:
            out.append("conflicto")
    except pyodbc.Error:
        out.append("error")
    finally:
        cn.close()


def con_proteccion(
    conn_str: str, horario: str, barrier: threading.Barrier, pausa: float, out: list
):
    cn = pyodbc.connect(conn_str, autocommit=False)
    barrier.wait()
    try:
        cur = cn.execute(
            "UPDATE dbo.exp_horarios SET estado='RESERVADO' " "WHERE id=? AND estado='DISPONIBLE'",
            horario,
        )
        if cur.rowcount != 1:
            cn.rollback()
            out.append("conflicto")
            return
        time.sleep(pausa)
        cn.execute(
            "INSERT INTO dbo.exp_citas VALUES (?,?,'PENDIENTE_PAGO')", str(uuid.uuid4()), horario
        )
        cn.commit()
        out.append("ok")
    except pyodbc.IntegrityError:
        cn.rollback()
        out.append("conflicto")
    except pyodbc.Error:
        cn.rollback()
        out.append("error")
    finally:
        cn.close()


def escenario(conn_str: str, nombre: str, fn, rondas: int, hilos: int, pausa: float) -> dict:
    admin = pyodbc.connect(conn_str, autocommit=True)
    for stmt in DDL.strip().split(";"):
        if stmt.strip():
            admin.execute(stmt)
    if nombre == "con_proteccion":
        admin.execute(INDEX)
    activas = []
    errores = 0
    t0 = time.perf_counter()
    for _ in range(rondas):
        horario = str(uuid.uuid4())
        admin.execute("INSERT INTO dbo.exp_horarios VALUES (?, 'DISPONIBLE')", horario)
        barrier, out = threading.Barrier(hilos), []
        ts = [
            threading.Thread(target=fn, args=(conn_str, horario, barrier, pausa, out))
            for _ in range(hilos)
        ]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        errores += out.count("error")
        activas.append(
            admin.execute(
                "SELECT COUNT(*) FROM dbo.exp_citas WHERE horario_id=? AND "
                "estado IN ('PENDIENTE_PAGO','CONFIRMADA')",
                horario,
            ).fetchone()[0]
        )
    admin.close()
    dobles = sum(1 for a in activas if a > 1)
    return {
        "escenario": nombre,
        "rondas": rondas,
        "reservas_simultaneas": hilos,
        "rondas_con_doble_reserva": dobles,
        "pct_rondas": round(100 * dobles / rondas, 1),
        "max_citas_activas": max(activas),
        "promedio_citas_activas": round(sum(activas) / rondas, 2),
        "errores": errores,
        "duracion_s": round(time.perf_counter() - t0, 1),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--conn", required=True)
    ap.add_argument("--rondas", type=int, default=30)
    ap.add_argument("--hilos", type=int, default=20)
    ap.add_argument("--proceso-ms", type=float, default=20)
    ap.add_argument("--out", default="docs/experiments/resultados")
    args = ap.parse_args()
    pausa = args.proceso_ms / 1000
    res = [
        escenario(args.conn, "sin_proteccion", sin_proteccion, args.rondas, args.hilos, pausa),
        escenario(args.conn, "con_proteccion", con_proteccion, args.rondas, args.hilos, pausa),
    ]
    out = ROOT / args.out / "p03a"
    out.mkdir(parents=True, exist_ok=True)
    (out / "resultado.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for r in res:
        print(json.dumps(r, ensure_ascii=False))


if __name__ == "__main__":
    main()
