# Experimentos (sección 12 del enunciado)

Ejecutados el 28 de noviembre de 2026. Scripts en `scripts/experiments/`, datos crudos en `resultados/`,
gráficos en `graficos/`. Detalle y discusión en el informe final (sección 2.7).

## Entornos

- **Azure** (`https://medilo-backend.duckdns.org`): solo pruebas no destructivas (balanceo, carga ligera, seguridad).
- **Local equivalente**: `compose.yaml` (4 réplicas, 2 workers de Gunicorn cada una, Nginx) con SQL Server 2025 y el
  esquema de las 46 migraciones. Para medir capacidad se usó un Nginx sin límite de tasa
  (`scripts/experiments/compose.experiment.yaml`), porque todo el tráfico sale de una IP.

## Cómo reproducir

```powershell
docker compose up -d --build; docker compose --profile migrate run --rm migrate
python scripts/experiments/p01_p02_una_vs_cuatro.py          # pruebas 1 y 2
python scripts/experiments/p03a_con_sin_proteccion.py --conn "<ODBC>"   # prueba 3(a)
python scripts/experiments/p03b_reserva_concurrente.py       # prueba 3(b)
python scripts/experiments/p04_caida_api.py                  # prueba 4
docker compose -f compose.yaml -f scripts/experiments/compose.sqlproxy.yaml up -d
python scripts/experiments/p06_local_base_caida.py           # prueba 6 (local)
python scripts/experiments/p10_seguridad.py                  # prueba 10 (Azure)
python scripts/experiments/p10b_roles_local.py               # prueba 10(b) (local)
python scripts/experiments/p_azure_balanceo.py               # distribución en Azure
python scripts/experiments/p_azure_monitor.py --nombre p05_caida_vm --duracion 300   # pruebas 5-7 en Azure
python scripts/experiments/graficos.py
```

## Resultados

### Pruebas 1 y 2: una API frente a cuatro (local, GET /api/v1/services, 30 s por nivel)

| Configuración | Usuarios | Req/s | Promedio (ms) | p95 (ms) | Éxito |
|---|---|---|---|---|---|
| 1 api | 10 | 96.6 | 103.7 | 158.1 | 100.0 % |
| 1 api | 25 | 109.8 | 228.3 | 289.5 | 100.0 % |
| 1 api | 50 | 115.7 | 435.5 | 542.3 | 100.0 % |
| 1 api | 100 | 124.4 | 814.0 | 958.6 | 100.0 % |
| 1 api | 150 | 118.0 | 1303.7 | 1510.9 | 100.0 % |
| 4 apis | 10 | 275.7 | 36.3 | 65.2 | 100.0 % |
| 4 apis | 25 | 261.7 | 95.7 | 215.6 | 100.0 % |
| 4 apis | 50 | 251.2 | 199.9 | 496.9 | 100.0 % |
| 4 apis | 100 | 236.2 | 427.4 | 957.8 | 100.0 % |
| 4 apis | 150 | 245.7 | 617.1 | 950.4 | 100.0 % |

### Prueba 3: reserva concurrente

- 3(a) sin protección: doble reserva en 30/30 rondas (20 citas por horario); con protección: 0/30.
- 3(b) a través de 4 réplicas: 9/9 rondas (N = 20, 50, 100) con exactamente una cita y 0 errores 5xx.

### Prueba 4: caída de api-2 bajo carga (local)

Antes: 100.0 % de éxito · durante: 100.0 % (0 fallidas) · después: 100.0 %.
Pico de latencia de ~2 s durante ~4 s mientras Nginx retira la réplica (`proxy_connect_timeout 2s`).

### Prueba 6: base principal inalcanzable (local)

`/health/live` 200; `/health/ready` 503; lecturas y escrituras 503 `READ_ONLY_MODE`; recuperación en < 1 s.
Hallazgo: la detección tarda 17–35 s por petición (timeout de ODBC).

### Prueba 10: seguridad

- Azure: 21/22 controles (falta: cabeceras de seguridad HTTP).
- Local (roles y pertenencia): 14/14.

### Balanceo en Azure

100 conexiones nuevas: {'MediloVM1': 50, 'MediloVM2': 50} · {'api-1': 27, 'api-2': 23, 'api-3': 25, 'api-4': 25} · 0 fallos.

## Pendientes (requieren acceso administrativo a Azure)

- Prueba 4 y 5 en Azure (detener una réplica / una VM con `p_azure_monitor.py` corriendo).
- Prueba 6-7 en Azure (quitar la regla de firewall de Azure SQL y leer desde Supabase).
- Prueba 8 (replicación) tras otorgar los permisos de las tablas nuevas en Supabase y MongoDB.
