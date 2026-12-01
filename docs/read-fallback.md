# Read fallback while Azure SQL is down

When the primary database is unreachable, the API stays in read-only mode: every write answers
`503 READ_ONLY_MODE`. Since 1.4.5, the most used reads keep working from the replicas, through the
**same endpoints**, so the Flutter portal and the Angular system need no change.

| Endpoint | Who | Served from | Audited |
|---|---|---|---|
| `GET /api/v1/public/services` | anyone | replica, then MongoDB | no (catalog text) |
| `GET /api/v1/services` | valid JWT, account `ACTIVO` in the replica | replica, then MongoDB | no |
| `GET /api/v1/specialties` | valid JWT, account `ACTIVO` | replica, then MongoDB | no |
| `GET /api/v1/doctors` | valid JWT, account `ACTIVO` | replica, then MongoDB | no |
| `GET /api/v1/appointments` | a patient (own appointments only, RLS) | replica, then MongoDB | yes, before the read; refused if the audit fails |
| `GET /api/v1/me` | any account `ACTIVO` in the replica (own roles, permissions, patient name; no e-mail) | replica | no |
| `GET /api/v1/invoices/{id}/checkout-status` | the invoice owner (newest payment; retries read as none pending) | replica | yes |
| `GET /api/v1/payments/{id}/refund-status` | the payment owner (newest refund) | replica | yes |
| `GET /api/v1/me/resultados-contingencia` | a patient (own results) | replica | yes |
| `GET /api/v1/contingencia/horarios-medicos` | any active account | replica, then MongoDB | yes |

Every response served from a replica carries the header `X-Data-Source` (`replica`, or `mongo`
when MongoDB Atlas is the source). Other GETs, and any doctor or administrator listing that is not
replicated, keep answering `503 READ_ONLY_MODE`.

MongoDB is the second source only when Supabase cannot be reached (a connection error). The
catalog then checks the account in the MongoDB `usuarios` snapshot: `ACTIVO` is served, another
state or a deleted account gets 403, and an account the snapshot does not hold is served after an
`AUTORIZADA_SIN_VERIFICAR_CUENTA` audit (refused if that audit fails). Own appointments are served
from MongoDB only when the snapshot holds the account as `ACTIVO` with exactly one patient,
audited first as `AUTORIZADA_VERIFICADA_EN_MONGO` (role permissions are not copied to MongoDB).
`/me`, checkout status and refund status need Supabase: MongoDB holds no roles or payments.

## Breaker and recovery

The first request that cannot reach Azure SQL opens a breaker for `READ_FALLBACK_WINDOW_SECONDS`
(default 20). While it is open, requests do not wait for the ODBC connection timeout again
(17 to 35 seconds each in the experiments): GETs with a fallback go straight to the replica and
the rest answer 503 at once. When the window ends, the next request tries Azure SQL again; if it
answers, the service is back to normal with no restart. Each Gunicorn worker keeps its own breaker.
`/health/live`, `/health/ready` and the contingency routes are never short-circuited, so readiness
still reports the real state of the database.

## Known limits

- Sign-in needs Azure SQL (it records security events), so only sessions opened before the outage
  can read during it.
- The doctor-specialty link and `medicos.duracion_cita_min` are not replicated: during the outage
  `GET /doctors` is not filtered by specialty and reports the schema default of 30 minutes.
- Not replicated, so they keep the read-only notice: availability, booking, the clinical profile
  (`/me/perfil-clinico`), the clinical history, saved cards (they live in Stripe and the
  patient-customer link is not replicated), laboratory work lists and the administration screens.
