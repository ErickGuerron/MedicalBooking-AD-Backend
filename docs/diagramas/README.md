# Diagramas de Medilo

Diagramas del informe final del proyecto (Aplicaciones Distribuidas). Cada diagrama tiene su fuente en
`fuentes/` (Mermaid `.mmd` o Python con matplotlib) y su imagen en `png/` (y `svg/` para los Mermaid).
Los diagramas entidad-relación `er-*` se generaron desde el catálogo de SQL Server de una base creada con
las 46 migraciones, así que coinciden con el esquema real.

Regenerar: `npx @mermaid-js/mermaid-cli -i fuentes/<n>.mmd -o png/<n>.png -s 2 -b white` y
`python fuentes/<n>.py png/<n>.png` para los dibujados con matplotlib.

## Requisitos de la entrega (sección 13 del enunciado)

| Requisito | Diagramas |
|---|---|
| 2. Diagrama de arquitectura distribuida | `00-arquitectura-distribuida`, `01-arquitectura-distribuida` (Mermaid), `02-despliegue-azure`, `19-balanceo-tolerancia-fallos` |
| 3. Diagrama entidad-relación y diccionario de datos | `er-nucleo`, `er-01` … `er-08`, y `../diccionario-datos.md` |
| 8. Replicación hacia Supabase y MongoDB | `08-flujo-replicacion-outbox`, `14-estados-entrega-evento`, `23-reconciliacion-watermark`, `24-modelo-replicas`, `09-secuencia-contingencia` |
| 9. Balanceo de carga y tolerancia a fallos | `19-balanceo-tolerancia-fallos`, `02-despliegue-azure` |

## Índice

| Archivo | Diagrama |
|---|---|
| [00-arquitectura-distribuida](png/00-arquitectura-distribuida.png) | Arquitectura distribuida de Medilo sobre Microsoft Azure (diagrama principal) |
| [01-arquitectura-distribuida](png/01-arquitectura-distribuida.png) | Arquitectura distribuida de Medilo |
| [02-despliegue-azure](png/02-despliegue-azure.png) | Diagrama de despliegue en Microsoft Azure |
| [03-casos-de-uso](png/03-casos-de-uso.png) | Diagrama de casos de uso (UML) |
| [04-arquitectura-hexagonal](png/04-arquitectura-hexagonal.png) | Arquitectura interna del backend: monolito modular hexagonal |
| [05-modulos-backend](png/05-modulos-backend.png) | Módulos del backend y servicios lógicos |
| [06-secuencia-reserva-concurrente](png/06-secuencia-reserva-concurrente.png) | Secuencia: dos reservas simultáneas del mismo horario |
| [07-secuencia-pago-stripe](png/07-secuencia-pago-stripe.png) | Secuencia del pago con Stripe (modo de prueba) |
| [08-flujo-replicacion-outbox](png/08-flujo-replicacion-outbox.png) | Flujo de replicación con Transactional Outbox |
| [09-secuencia-contingencia](png/09-secuencia-contingencia.png) | Secuencia: contingencia de solo lectura ante la caída de Azure SQL |
| [10-estados-cita](png/10-estados-cita.png) | Estados de una cita |
| [11-estados-orden-laboratorio](png/11-estados-orden-laboratorio.png) | Estados de una orden de laboratorio |
| [12-estados-pago-factura](png/12-estados-pago-factura.png) | Estados de pagos y facturas |
| [13-estados-tratamiento](png/13-estados-tratamiento.png) | Estados de un tratamiento |
| [14-estados-entrega-evento](png/14-estados-entrega-evento.png) | Estados de la entrega de un evento (outbox) |
| [15-flujo-notificaciones](png/15-flujo-notificaciones.png) | Flujo de notificaciones por correo (Brevo) |
| [16-secuencia-soap](png/16-secuencia-soap.png) | Secuencia del servicio SOAP |
| [17-pipeline-ci-cd](png/17-pipeline-ci-cd.png) | Integración y despliegue continuos |
| [18-secuencia-autenticacion](png/18-secuencia-autenticacion.png) | Secuencia de autenticación y autorización |
| [19-balanceo-tolerancia-fallos](png/19-balanceo-tolerancia-fallos.png) | Balanceo de carga y tolerancia a fallos en dos niveles |
| [20-componentes-flutter](png/20-componentes-flutter.png) | Arquitectura del portal Flutter (Clean Architecture por funcionalidad) |
| [21-componentes-angular](png/21-componentes-angular.png) | Arquitectura del sistema Angular (personal) |
| [22-flujo-punta-a-punta](png/22-flujo-punta-a-punta.png) | Flujo de negocio de punta a punta |
| [23-reconciliacion-watermark](png/23-reconciliacion-watermark.png) | Sincronización por watermark y reconciliación |
| [24-modelo-replicas](png/24-modelo-replicas.png) | Transformación del modelo entre las tres bases |
| [er-01-identidad](png/er-01-identidad.png) | Modelo ER: Identidad y acceso |
| [er-02-personas-agenda](png/er-02-personas-agenda.png) | Modelo ER: Personas, sedes y agenda |
| [er-03-citas](png/er-03-citas.png) | Modelo ER: Citas y consultas |
| [er-04-laboratorio](png/er-04-laboratorio.png) | Modelo ER: Laboratorio clínico |
| [er-05-historia](png/er-05-historia.png) | Modelo ER: Historia clínica |
| [er-06-pagos](png/er-06-pagos.png) | Modelo ER: Facturación y pagos |
| [er-07-sincronizacion](png/er-07-sincronizacion.png) | Modelo ER: Sincronización y notificaciones |
| [er-08-conocimiento](png/er-08-conocimiento.png) | Modelo ER: Conocimiento clínico y propuestas |
| [er-nucleo](png/er-nucleo.png) | Modelo ER del núcleo transaccional (entidades exigidas) |
