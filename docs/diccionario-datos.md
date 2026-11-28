# Diccionario de datos de Medilo (Azure SQL)

Generado desde el catálogo de SQL Server (`sys.tables`, `sys.columns`, `sys.foreign_keys`, `sys.check_constraints`,
`sys.indexes`, `sys.triggers`) de una base creada con las 46 migraciones de `migrations/` (versión 1.3.0).

**75 tablas · 626 columnas · 120 claves foráneas · 131 CHECK · 34 UNIQUE · 10 índices únicos filtrados · 6 triggers**

Diagramas por área: `diagramas/png/er-*.png`.

## Identidad y acceso

### `usuarios`

Cuenta de acceso de cada persona (paciente o personal): correo, nombres, estado y control de bloqueo. No guarda la contraseña.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `auth_provider_id` | varchar(128) | Sí | único filtrado UX_usuarios_auth_provider | Auth provider id |
| `email` | varchar(255) | No | UNIQUE; CHECK | Correo electrónico, usado como identificador de inicio de sesión |
| `telefono` | varchar(25) | Sí |  | Número de teléfono |
| `nombre` | nvarchar(100) | No |  | Nombre |
| `apellido` | nvarchar(100) | No |  | Apellido |
| `estado` | varchar(20) | No | CHECK; DEFAULT 'ACTIVO' | Estado del ciclo de vida del registro. Valores: BLOQUEADO, INACTIVO, ACTIVO |
| `email_verificado_en` | datetime2 | Sí |  | Fecha y hora UTC: email verificado |
| `bloqueado_hasta` | datetime2 | Sí |  | Fin del bloqueo temporal de la cuenta tras 5 intentos fallidos |
| `creado_en` | datetime2 | No |  | Fecha y hora UTC de creación del registro |
| `actualizado_en` | datetime2 | No |  | Fecha y hora UTC de la última actualización |
| `version_fila` | rowversion | No |  | Versión de fila (rowversion) que el motor incrementa en cada cambio; sirve para la concurrencia optimista y para la sincronización por watermark |

Restricciones CHECK:

- `CK_usuarios_email_no_vacio`: `(len(ltrim(rtrim([email])))>(0))`
- `CK_usuarios_estado`: `([estado]='BLOQUEADO' OR [estado]='INACTIVO' OR [estado]='ACTIVO')`

Índices únicos:

- `UX_usuarios_auth_provider` (auth_provider_id) WHERE `([auth_provider_id] IS NOT NULL)`

### `roles`

Catálogo de los cuatro roles del sistema: PACIENTE, LABORATORISTA, MEDICO y ADMINISTRADOR.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | int | No | PK; IDENTITY | Identificador numérico del registro |
| `nombre` | varchar(40) | No | UNIQUE | Nombre |

### `usuarios_roles`

Relación muchos a muchos entre usuarios y roles.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `usuario_id` | uniqueidentifier | No | PK; FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `rol_id` | int | No | PK; FK → roles.id | Referencia a roles (catálogo de los cuatro roles del sistema) |

### `permisos`

Catálogo de permisos granulares (por ejemplo citas.reservar o resultados.registrar).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | int | No | PK; IDENTITY | Identificador numérico del registro |
| `codigo` | varchar(120) | No | UNIQUE | Código único y estable del registro |
| `recurso` | varchar(80) | No |  | Tipo de recurso accedido |
| `accion` | varchar(40) | No |  | Acción realizada |
| `descripcion` | nvarchar(300) | Sí |  | Descripción en texto libre |

### `roles_permisos`

Asignación de permisos a cada rol (RBAC).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `rol_id` | int | No | PK; FK → roles.id | Referencia a roles (catálogo de los cuatro roles del sistema) |
| `permiso_id` | int | No | PK; FK → permisos.id | Referencia a permisos (catálogo de permisos granulares (por ejemplo citas.reservar o resultados.registrar)) |

### `credenciales_usuario`

Hash Argon2id de la contraseña, separado del perfil para que nunca se replique.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `usuario_id` | uniqueidentifier | No | PK; FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `password_hash` | varchar(255) | No | CHECK | Hash Argon2id de la contraseña |
| `actualizado_en` | datetime2 | No |  | Fecha y hora UTC de la última actualización |
| `intentos_fallidos` | int | No | CHECK; DEFAULT 0 | Inicios de sesión fallidos consecutivos |

Restricciones CHECK:

- `CK_credenciales_hash`: `(len([password_hash])>(0))`
- `CK_credenciales_intentos`: `([intentos_fallidos]>=(0))`

### `verificaciones_correo`

Tokens de un solo uso para verificar el correo o activar la cuenta del personal.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `usuario_id` | uniqueidentifier | No | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `token_hash` | char(64) | No | UNIQUE | Hash del token de un solo uso (el token en claro nunca se guarda) |
| `creado_en` | datetime2 | No |  | Fecha y hora UTC de creación del registro |
| `expira_en` | datetime2 | No |  | Fecha y hora UTC de expiración |
| `usado_en` | datetime2 | Sí |  | Fecha y hora UTC en que se usó el token |

### `restablecimientos_contrasena`

Tokens de un solo uso para recuperar la contraseña.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `usuario_id` | uniqueidentifier | No | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `token_hash` | char(64) | No | UNIQUE | Hash del token de un solo uso (el token en claro nunca se guarda) |
| `creado_en` | datetime2 | No |  | Fecha y hora UTC de creación del registro |
| `expira_en` | datetime2 | No |  | Fecha y hora UTC de expiración |
| `usado_en` | datetime2 | Sí |  | Fecha y hora UTC en que se usó el token |

### `accesos_paciente`

Concesiones explícitas de acceso de un profesional a los datos de un paciente.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `paciente_id` | uniqueidentifier | No | FK → pacientes.id | Referencia a pacientes (perfil del paciente) |
| `medico_id` | uniqueidentifier | No | FK → medicos.id | Referencia a medicos (perfil profesional del médico vinculado a su usuario (registro profesional)) |
| `alcance` | varchar(80) | No |  | Alcance |
| `fundamento` | varchar(40) | No |  | Fundamento |
| `otorgado_en` | datetime2 | No |  | Fecha y hora UTC: otorgado |
| `expira_en` | datetime2 | Sí |  | Fecha y hora UTC de expiración |
| `revocado_en` | datetime2 | Sí |  | Fecha y hora UTC: revocado |
| `autorizado_por` | uniqueidentifier | Sí | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `version_fila` | rowversion | No |  | Versión de fila (rowversion) que el motor incrementa en cada cambio; sirve para la concurrencia optimista y para la sincronización por watermark |

Restricciones CHECK:

- `CK_accesos_expira`: `([expira_en] IS NULL OR [expira_en]>[otorgado_en])`

### `eventos_seguridad`

Bitácora de eventos de seguridad: inicios de sesión, fallos y bloqueos.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `usuario_id` | uniqueidentifier | Sí | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `tipo_evento` | varchar(100) | No |  | Tipo de evento |
| `severidad` | varchar(20) | No | CHECK | Severidad. Valores: CRITICA, ALTA, AVISO, INFO |
| `resultado` | varchar(30) | No |  | Resultado de la operación |
| `direccion_ip` | varchar(45) | Sí |  | Direccion ip |
| `correlation_id` | uniqueidentifier | Sí |  | Identificador de correlación de la petición HTTP que originó el registro |
| `detalle_sanitizado` | nvarchar(1000) | Sí |  | Detalle sanitizado |
| `ocurrido_en` | datetime2 | No |  | Fecha y hora UTC: ocurrido |

Restricciones CHECK:

- `CK_eventos_seguridad_severidad`: `([severidad]='CRITICA' OR [severidad]='ALTA' OR [severidad]='AVISO' OR [severidad]='INFO')`

### `auditoria_accesos`

Registro de quién accedió a qué dato clínico, con qué resultado y en qué petición.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `usuario_id` | uniqueidentifier | Sí | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `paciente_id` | uniqueidentifier | Sí | FK → pacientes.id | Referencia a pacientes (perfil del paciente) |
| `entidad` | varchar(80) | No |  | Entidad |
| `entidad_id` | uniqueidentifier | Sí |  | Entidad id |
| `accion` | varchar(40) | No |  | Acción realizada |
| `fecha_evento` | datetime2 | No |  | Fecha evento |
| `ip_origen` | varchar(45) | Sí |  | Ip origen |
| `resultado` | varchar(30) | No |  | Resultado de la operación |
| `correlation_id` | uniqueidentifier | Sí |  | Identificador de correlación de la petición HTTP que originó el registro |
| `motivo_acceso` | nvarchar(250) | Sí |  | Motivo acceso |

## Personas, sedes y agenda

### `pacientes`

Perfil del paciente: documento único, fecha de nacimiento, sexo y datos clínicos que afectan los rangos.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `usuario_id` | uniqueidentifier | No | FK → usuarios.id; UNIQUE | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `tipo_documento` | varchar(20) | Sí | único filtrado UX_pacientes_documento | Tipo documento |
| `numero_documento` | varchar(30) | Sí | único filtrado UX_pacientes_documento | Numero documento |
| `fecha_nacimiento` | date | Sí |  | Fecha de nacimiento, usada para calcular la edad en los rangos |
| `sexo_registrado` | varchar(30) | Sí |  | Sexo registrado |
| `contacto_emergencia` | nvarchar(150) | Sí |  | Contacto emergencia |
| `telefono_emergencia` | varchar(25) | Sí |  | Telefono emergencia |
| `creado_en` | datetime2 | No |  | Fecha y hora UTC de creación del registro |
| `altitud_residencia_m` | int | Sí | CHECK | Altitud residencia m |
| `fumador` | bit | Sí |  | Fumador |
| `cigarrillos_dia` | int | Sí | CHECK | Cigarrillos dia |

Restricciones CHECK:

- `CK_pacientes_altitud`: `([altitud_residencia_m] IS NULL OR [altitud_residencia_m]>=(0) AND [altitud_residencia_m]<=(8848))`
- `CK_pacientes_cigarrillos`: `([cigarrillos_dia] IS NULL OR [cigarrillos_dia]>=(0) AND [cigarrillos_dia]<=(200))`
- `CK_pacientes_fumador_cigarrillos`: `([cigarrillos_dia] IS NULL OR [fumador]=(1))`

Índices únicos:

- `UX_pacientes_documento` (tipo_documento, numero_documento) WHERE `([numero_documento] IS NOT NULL)`

### `medicos`

Perfil profesional del médico vinculado a su usuario (registro profesional).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `usuario_id` | uniqueidentifier | No | FK → usuarios.id; UNIQUE | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `registro_profesional` | varchar(80) | No | UNIQUE | Número de registro profesional del médico |
| `duracion_cita_min` | int | No | CHECK; DEFAULT 30 | Duración de las citas del médico en minutos |
| `activo` | bit | No | DEFAULT 1 | Indica si el registro está activo (1) o desactivado (0) |

Restricciones CHECK:

- `CK_medicos_duracion`: `([duracion_cita_min]>(0))`

### `especialidades`

Catálogo de especialidades médicas.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | int | No | PK; IDENTITY | Identificador numérico del registro |
| `nombre` | nvarchar(100) | No | UNIQUE | Nombre |
| `descripcion` | nvarchar(500) | Sí |  | Descripción en texto libre |
| `activo` | bit | No | DEFAULT 1 | Indica si el registro está activo (1) o desactivado (0) |

### `medicos_especialidades`

Especialidades que ejerce cada médico.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `medico_id` | uniqueidentifier | No | PK; FK → medicos.id | Referencia a medicos (perfil profesional del médico vinculado a su usuario (registro profesional)) |
| `especialidad_id` | int | No | PK; FK → especialidades.id | Referencia a especialidades (catálogo de especialidades médicas) |

### `sedes`

Sedes físicas del laboratorio, con su zona horaria.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `nombre` | nvarchar(150) | No |  | Nombre |
| `direccion` | nvarchar(300) | Sí |  | Dirección |
| `zona_horaria` | varchar(80) | No | DEFAULT 'America/Guayaquil' | Zona horaria IANA de la sede (America/Guayaquil) |
| `activo` | bit | No | DEFAULT 1 | Indica si el registro está activo (1) o desactivado (0) |

### `consultorios`

Consultorios o salas de cada sede.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `sede_id` | uniqueidentifier | No | FK → sedes.id; UNIQUE (sede_id, nombre) | Referencia a sedes (sedes físicas del laboratorio) |
| `nombre` | nvarchar(80) | No | UNIQUE (sede_id, nombre) | Nombre |
| `activo` | bit | No | DEFAULT 1 | Indica si el registro está activo (1) o desactivado (0) |

### `servicios_medicos`

Catálogo de servicios con precio, duración y dependencias (por ejemplo, toma de muestra).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `especialidad_id` | int | Sí | FK → especialidades.id | Referencia a especialidades (catálogo de especialidades médicas) |
| `nombre` | nvarchar(150) | No |  | Nombre |
| `duracion_min` | int | No | CHECK | Duración en minutos |
| `precio_base` | decimal(18,2) | No | CHECK | Precio base del servicio |
| `moneda` | char(3) | No | DEFAULT 'USD' | Código ISO 4217 de la moneda (por ejemplo USD) |
| `activo` | bit | No | DEFAULT 1 | Indica si el registro está activo (1) o desactivado (0) |
| `requiere_orden_medica` | bit | No | DEFAULT 0 | Indicador booleano: requiere orden medica |
| `servicio_adicional_id` | uniqueidentifier | Sí | FK → servicios_medicos.id | Referencia a servicios_medicos (catálogo de servicios con precio) |
| `franja` | varchar(10) | No | CHECK; DEFAULT 'TARDE' | Franja. Valores: TARDE, MANANA |

Restricciones CHECK:

- `CK_servicios_duracion`: `([duracion_min]>(0))`
- `CK_servicios_franja`: `([franja]='TARDE' OR [franja]='MANANA')`
- `CK_servicios_precio`: `([precio_base]>=(0))`

### `agendas`

Agenda de un médico en un consultorio para un servicio.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `medico_id` | uniqueidentifier | No | FK → medicos.id | Referencia a medicos (perfil profesional del médico vinculado a su usuario (registro profesional)) |
| `consultorio_id` | uniqueidentifier | No | FK → consultorios.id | Referencia a consultorios (consultorios o salas de cada sede) |
| `fecha_inicio` | date | No |  | Fecha de inicio |
| `fecha_fin` | date | Sí |  | Fecha de fin |
| `activa` | bit | No | DEFAULT 1 | Indica si el registro está activo (1) o desactivado (0) |

Restricciones CHECK:

- `CK_agendas_fechas`: `([fecha_fin] IS NULL OR [fecha_fin]>=[fecha_inicio])`

### `horarios_disponibles`

Franjas reservables de una agenda, con estado DISPONIBLE, RESERVADO o BLOQUEADO.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `agenda_id` | uniqueidentifier | No | FK → agendas.id; UNIQUE (agenda_id, inicio_utc) | Referencia a agendas (agenda de un médico en un consultorio para un servicio) |
| `inicio_utc` | datetime2 | No | UNIQUE (agenda_id, inicio_utc) | Inicio de la franja en UTC |
| `fin_utc` | datetime2 | No |  | Fin de la franja en UTC |
| `estado` | varchar(20) | No | CHECK; DEFAULT 'DISPONIBLE' | Estado del ciclo de vida del registro. Valores: BLOQUEADO, RESERVADO, DISPONIBLE |
| `version_fila` | rowversion | No |  | Versión de fila (rowversion) que el motor incrementa en cada cambio; sirve para la concurrencia optimista y para la sincronización por watermark |

Restricciones CHECK:

- `CK_horarios_estado`: `([estado]='BLOQUEADO' OR [estado]='RESERVADO' OR [estado]='DISPONIBLE')`
- `CK_horarios_rango`: `([fin_utc]>[inicio_utc])`

### `horarios_trabajo_medico`

Horario semanal declarado por el médico (día, hora de inicio y fin).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `dia_semana` | tinyint | No | único UQ_horarios_trabajo_version_inicio; CHECK | Día de la semana (1 = lunes … 7 = domingo) |
| `inicio` | time(0) | No | único UQ_horarios_trabajo_version_inicio | Inicio |
| `fin` | time(0) | No |  | Fin |
| `actualizado_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC de la última actualización |
| `version_id` | uniqueidentifier | No | FK → horarios_trabajo_version.id; único UQ_horarios_trabajo_version_inicio | Referencia a horarios_trabajo_version (versión del horario semanal del médico) |

Restricciones CHECK:

- `CK_horarios_trabajo_dia`: `([dia_semana]>=(0) AND [dia_semana]<=(6))`
- `CK_horarios_trabajo_rango`: `([fin]>[inicio])`

Índices únicos:

- `UQ_horarios_trabajo_version_inicio` (version_id, dia_semana, inicio)

### `horarios_trabajo_version`

Versión del horario semanal del médico, para detectar cambios concurrentes.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `medico_id` | uniqueidentifier | No | FK → medicos.id; UNIQUE (medico_id, vigente_desde) | Referencia a medicos (perfil profesional del médico vinculado a su usuario (registro profesional)) |
| `vigente_desde` | date | No | UNIQUE (medico_id, vigente_desde) | Fecha desde la que la versión está vigente |
| `creado_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC de creación del registro |

## Citas y consultas

### `citas`

Reserva de un horario por un paciente; núcleo del proceso de agendamiento.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `paciente_id` | uniqueidentifier | No | FK → pacientes.id | Referencia a pacientes (perfil del paciente) |
| `horario_id` | uniqueidentifier | No | FK → horarios_disponibles.id; único filtrado UX_citas_horario_activa | Referencia a horarios_disponibles (franjas reservables de una agenda) |
| `servicio_id` | uniqueidentifier | No | FK → servicios_medicos.id | Referencia a servicios_medicos (catálogo de servicios con precio) |
| `estado` | varchar(25) | No | CHECK; DEFAULT 'PENDIENTE_PAGO' | Estado del ciclo de vida del registro. Valores: NO_ASISTIO, EXPIRADA, CANCELADA, COMPLETADA, CONFIRMADA, PENDIENTE_PAGO |
| `motivo` | nvarchar(500) | Sí |  | Motivo indicado por el usuario |
| `reservada_en` | datetime2 | No |  | Fecha y hora UTC: reservada |
| `confirmada_en` | datetime2 | Sí |  | Fecha y hora UTC: confirmada |
| `cancelada_en` | datetime2 | Sí |  | Fecha y hora UTC: cancelada |
| `expiracion_reserva` | datetime2 | Sí |  | Expiracion reserva |
| `clave_idempotencia` | varchar(100) | No | UNIQUE | Clave de idempotencia enviada por el cliente; evita duplicados por reintentos |
| `version_fila` | rowversion | No |  | Versión de fila (rowversion) que el motor incrementa en cada cambio; sirve para la concurrencia optimista y para la sincronización por watermark |
| `motivo_cancelacion_codigo` | varchar(40) | Sí | CHECK | Motivo cancelacion codigo. Valores: OTRO_MEDICO, IMPREVISTO_MEDICO |
| `motivo_cancelacion_texto` | nvarchar(1500) | Sí |  | Motivo cancelacion texto |
| `reembolso_automatico` | varchar(40) | Sí |  | Reembolso automatico |

Restricciones CHECK:

- `CK_citas_estado`: `([estado]='NO_ASISTIO' OR [estado]='EXPIRADA' OR [estado]='CANCELADA' OR [estado]='COMPLETADA' OR [estado]='CONFIRMADA' OR [estado]='PENDIENTE_PAGO')`
- `CK_citas_motivo_cancelacion_codigo`: `([motivo_cancelacion_codigo] IS NULL OR ([motivo_cancelacion_codigo]='OTRO_MEDICO' OR [motivo_cancelacion_codigo]='IMPREVISTO_MEDICO'))`

Índices únicos:

- `UX_citas_horario_activa` (horario_id) WHERE `([estado] IN ('PENDIENTE_PAGO', 'CONFIRMADA'))`

### `historial_estados_cita`

Bitácora inmutable de cada cambio de estado de una cita.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `cita_id` | uniqueidentifier | No | FK → citas.id | Referencia a citas (reserva de un horario por un paciente) |
| `usuario_id` | uniqueidentifier | Sí | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `estado_anterior` | varchar(25) | Sí |  | Estado anterior |
| `estado_nuevo` | varchar(25) | No | CHECK | Estado nuevo. Valores: NO_ASISTIO, EXPIRADA, CANCELADA, COMPLETADA, CONFIRMADA, PENDIENTE_PAGO |
| `motivo` | nvarchar(500) | Sí |  | Motivo indicado por el usuario |
| `cambiado_en` | datetime2 | No |  | Fecha y hora UTC: cambiado |

Restricciones CHECK:

- `CK_historial_citas_estado_nuevo`: `([estado_nuevo]='NO_ASISTIO' OR [estado_nuevo]='EXPIRADA' OR [estado_nuevo]='CANCELADA' OR [estado_nuevo]='COMPLETADA' OR [estado_nuevo]='CONFIRMADA' OR [estado_nuevo]='PENDIENTE_PAGO')`

### `aprobaciones_cancelacion_medico`

Decisiones del administrador sobre cancelaciones del médico fuera de plazo o de límite.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `cita_id` | uniqueidentifier | No | FK → citas.id; UNIQUE | Referencia a citas (reserva de un horario por un paciente) |
| `aprobado_por` | uniqueidentifier | No | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `motivo` | nvarchar(1500) | No | CHECK | Motivo indicado por el usuario |
| `aprobado_en` | datetime2 | No |  | Fecha y hora UTC: aprobado |

Restricciones CHECK:

- `CK_aprobaciones_cancelacion_motivo`: `(len(ltrim(rtrim([motivo])))>(0))`

### `consultas_medicas`

Atención médica asociada a una cita: motivo, observaciones, plan y estado.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `cita_id` | uniqueidentifier | No | FK → citas.id; UNIQUE | Referencia a citas (reserva de un horario por un paciente) |
| `inicio_atencion` | datetime2 | Sí |  | Inicio atencion |
| `fin_atencion` | datetime2 | Sí |  | Fin atencion |
| `motivo_consulta` | nvarchar(1000) | Sí |  | Motivo consulta |
| `observaciones` | nvarchar(max) | Sí |  | Observaciones en texto libre |
| `plan_tratamiento` | nvarchar(max) | Sí |  | Plan tratamiento |
| `estado` | varchar(25) | No | CHECK; DEFAULT 'ABIERTA' | Estado del ciclo de vida del registro. Valores: CERRADA, ABIERTA |
| `version_fila` | rowversion | No |  | Versión de fila (rowversion) que el motor incrementa en cada cambio; sirve para la concurrencia optimista y para la sincronización por watermark |

Restricciones CHECK:

- `CK_consultas_estado`: `([estado]='CERRADA' OR [estado]='ABIERTA')`
- `CK_consultas_rango`: `([fin_atencion] IS NULL OR [inicio_atencion] IS NULL OR [fin_atencion]>=[inicio_atencion])`

### `tratamientos`

Tratamiento prescrito en una cita, con estado ACTIVO, SUSPENDIDO o FINALIZADO.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `cita_id` | uniqueidentifier | No | FK → citas.id | Referencia a citas (reserva de un horario por un paciente) |
| `descripcion` | nvarchar(1000) | No | CHECK | Descripción en texto libre |
| `estado` | varchar(20) | No | CHECK; DEFAULT 'ACTIVO' | Estado del ciclo de vida del registro. Valores: SUSPENDIDO, FINALIZADO, ACTIVO |
| `fecha_inicio` | date | No |  | Fecha de inicio |
| `fecha_fin` | date | Sí |  | Fecha de fin |
| `creado_en` | datetime2 | No |  | Fecha y hora UTC de creación del registro |
| `actualizado_en` | datetime2 | No |  | Fecha y hora UTC de la última actualización |

Restricciones CHECK:

- `CK_tratamientos_descripcion`: `(len(ltrim(rtrim([descripcion])))>(0))`
- `CK_tratamientos_estado`: `([estado]='SUSPENDIDO' OR [estado]='FINALIZADO' OR [estado]='ACTIVO')`
- `CK_tratamientos_fechas`: `([fecha_fin] IS NULL OR [fecha_fin]>=[fecha_inicio])`
- `CK_tratamientos_finalizado`: `([estado]<>'FINALIZADO' OR [fecha_fin] IS NOT NULL)`

### `tratamientos_seguimientos`

Notas de seguimiento de un tratamiento, de solo inserción.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `secuencia` | bigint | No | UNIQUE; IDENTITY | Número secuencial de inserción; ordena registros con el mismo instante |
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `tratamiento_id` | uniqueidentifier | No | FK → tratamientos.id | Referencia a tratamientos (tratamiento prescrito en una cita) |
| `nota` | nvarchar(2000) | No | CHECK | Nota en texto libre |
| `registrado_por` | uniqueidentifier | No | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `registrado_en` | datetime2 | No |  | Fecha y hora UTC: registrado |

Restricciones CHECK:

- `CK_seguimientos_nota`: `(len(ltrim(rtrim([nota])))>(0))`

Triggers: `TR_tratamientos_seguimientos_inmutables` (inmutabilidad)

## Laboratorio clínico

### `tipos_prueba_laboratorio`

Catálogo de pruebas de laboratorio (biometría, ferritina, glucosa, perfil lipídico).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `codigo` | varchar(50) | No | UNIQUE | Código único y estable del registro |
| `nombre` | nvarchar(150) | No |  | Nombre |
| `descripcion` | nvarchar(500) | Sí |  | Descripción en texto libre |
| `unidad_predeterminada` | varchar(40) | Sí |  | Unidad predeterminada |
| `activo` | bit | No | DEFAULT 1 | Indica si el registro está activo (1) o desactivado (0) |

### `ordenes_laboratorio`

Orden de laboratorio emitida por un médico o solicitada por el paciente.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `paciente_id` | uniqueidentifier | No | FK → pacientes.id | Referencia a pacientes (perfil del paciente) |
| `medico_id` | uniqueidentifier | Sí | FK → medicos.id | Referencia a medicos (perfil profesional del médico vinculado a su usuario (registro profesional)) |
| `consulta_id` | uniqueidentifier | Sí | FK → consultas_medicas.id | Referencia a consultas_medicas (atención médica asociada a una cita) |
| `fecha_orden` | datetime2 | No |  | Fecha orden |
| `prioridad` | varchar(20) | No | CHECK; DEFAULT 'NORMAL' | Prioridad de la orden. Valores: URGENTE, NORMAL |
| `estado` | varchar(25) | No | CHECK; DEFAULT 'SOLICITADA' | Estado del ciclo de vida del registro. Valores: CANCELADA, COMPLETADA, EN_PROCESO, SOLICITADA |
| `observaciones` | nvarchar(1000) | Sí |  | Observaciones en texto libre |
| `version_fila` | rowversion | No |  | Versión de fila (rowversion) que el motor incrementa en cada cambio; sirve para la concurrencia optimista y para la sincronización por watermark |
| `origen` | varchar(20) | No | DEFAULT 'MEDICO' | Origen |
| `confirmada_en` | datetime2 | Sí |  | Fecha y hora UTC: confirmada |

Restricciones CHECK:

- `CK_ordenes_estado`: `([estado]='CANCELADA' OR [estado]='COMPLETADA' OR [estado]='EN_PROCESO' OR [estado]='SOLICITADA')`
- `CK_ordenes_origen`: `([origen]='MEDICO' AND [medico_id] IS NOT NULL OR [origen]='PACIENTE' AND [medico_id] IS NULL)`
- `CK_ordenes_prioridad`: `([prioridad]='URGENTE' OR [prioridad]='NORMAL')`

### `ordenes_laboratorio_detalle`

Pruebas incluidas en una orden, con su estado individual.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `orden_id` | uniqueidentifier | No | FK → ordenes_laboratorio.id | Referencia a ordenes_laboratorio (orden de laboratorio emitida por un médico o solicitada por el paciente) |
| `tipo_prueba_id` | uniqueidentifier | No | FK → tipos_prueba_laboratorio.id | Referencia a tipos_prueba_laboratorio (catálogo de pruebas de laboratorio (biometría) |
| `estado` | varchar(25) | No | CHECK; DEFAULT 'PENDIENTE' | Estado del ciclo de vida del registro. Valores: CANCELADO, COMPLETADO, EN_PROCESO, PENDIENTE |
| `fecha_toma_muestra` | datetime2 | Sí |  | Fecha toma muestra |
| `fecha_resultado` | datetime2 | Sí |  | Fecha resultado |
| `version_fila` | rowversion | No |  | Versión de fila (rowversion) que el motor incrementa en cada cambio; sirve para la concurrencia optimista y para la sincronización por watermark |

Restricciones CHECK:

- `CK_orden_detalle_estado`: `([estado]='CANCELADO' OR [estado]='COMPLETADO' OR [estado]='EN_PROCESO' OR [estado]='PENDIENTE')`

### `resultados_laboratorio`

Valor medido de un analito, con unidad, contexto de la muestra y estado de embarazo.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `detalle_orden_id` | uniqueidentifier | No | FK → ordenes_laboratorio_detalle.id | Referencia a ordenes_laboratorio_detalle (pruebas incluidas en una orden) |
| `codigo_analito` | varchar(60) | Sí |  | Codigo analito |
| `analito_id` | uniqueidentifier | Sí | FK → conocimiento_analitos.id | Referencia a conocimiento_analitos (analitos con código loinc) |
| `nombre_analito` | nvarchar(150) | No |  | Nombre analito |
| `valor_texto` | nvarchar(300) | Sí |  | Valor textual o codificado |
| `valor_numerico` | decimal(18,6) | Sí |  | Valor numérico medido |
| `unidad` | varchar(40) | Sí |  | Unidad de medida (UCUM) |
| `referencia_min` | decimal(18,6) | Sí |  | Duración en minutos: referencia |
| `referencia_max` | decimal(18,6) | Sí |  | Referencia max |
| `interpretacion` | varchar(25) | Sí | CHECK | Interpretacion. Valores: NO_EVALUABLE, ALTO, DENTRO_REFERENCIA, BAJO |
| `referencia_aplicada_id` | uniqueidentifier | Sí | FK → conocimiento_referencias.id | Referencia a conocimiento_referencias (rangos de referencia por analito) |
| `referencia_version` | int | Sí | FK → conocimiento_referencias.version | Referencia a conocimiento_referencias (rangos de referencia por analito) |
| `metodo_analitico` | nvarchar(150) | Sí |  | Metodo analitico |
| `tipo_muestra` | varchar(80) | Sí |  | Tipo muestra |
| `validado_por` | uniqueidentifier | Sí | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `validado_en` | datetime2 | Sí |  | Fecha y hora UTC de la validación |
| `version_fila` | rowversion | No |  | Versión de fila (rowversion) que el motor incrementa en cada cambio; sirve para la concurrencia optimista y para la sincronización por watermark |
| `contexto_muestra` | varchar(100) | Sí |  | Contexto muestra |
| `estado_embarazo` | varchar(3) | Sí | CHECK | Estado embarazo. Valores: T3, T2, T1, NO |

Restricciones CHECK:

- `CK_resultados_estado_embarazo`: `([estado_embarazo] IS NULL OR ([estado_embarazo]='T3' OR [estado_embarazo]='T2' OR [estado_embarazo]='T1' OR [estado_embarazo]='NO'))`
- `CK_resultados_interpretacion`: `([interpretacion] IS NULL OR ([interpretacion]='NO_EVALUABLE' OR [interpretacion]='ALTO' OR [interpretacion]='DENTRO_REFERENCIA' OR [interpretacion]='BAJO'))`
- `CK_resultados_rango`: `([referencia_min] IS NULL OR [referencia_max] IS NULL OR [referencia_min]<=[referencia_max])`
- `CK_resultados_referencia_version`: `([referencia_aplicada_id] IS NULL AND [referencia_version] IS NULL OR [referencia_aplicada_id] IS NOT NULL AND [referencia_version] IS NOT NULL)`
- `CK_resultados_valor_presente`: `([valor_numerico] IS NOT NULL OR [valor_texto] IS NOT NULL OR [interpretacion]='NO_EVALUABLE')`

### `resultados_laboratorio_revisiones`

Historial de correcciones de un resultado, sin perder el valor anterior.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `resultado_id` | uniqueidentifier | No | FK → resultados_laboratorio.id | Referencia a resultados_laboratorio (valor medido de un analito) |
| `interpretacion_sistema` | varchar(25) | Sí | CHECK | Interpretacion sistema. Valores: NO_EVALUABLE, ALTO, DENTRO_REFERENCIA, BAJO |
| `interpretacion_final` | varchar(25) | No | CHECK | Interpretacion final. Valores: NO_EVALUABLE, ALTO, DENTRO_REFERENCIA, BAJO |
| `corregida` | bit | No |  | Corregida |
| `motivo` | nvarchar(1000) | Sí |  | Motivo indicado por el usuario |
| `revisado_por` | uniqueidentifier | No |  | Profesional que hizo la revisión |
| `revisado_en` | datetime2 | No |  | Fecha y hora UTC de la revisión |

Restricciones CHECK:

- `CK_revisiones_final`: `([interpretacion_final]='NO_EVALUABLE' OR [interpretacion_final]='ALTO' OR [interpretacion_final]='DENTRO_REFERENCIA' OR [interpretacion_final]='BAJO')`
- `CK_revisiones_motivo`: `([corregida]=(0) OR [motivo] IS NOT NULL)`
- `CK_revisiones_sistema`: `([interpretacion_sistema] IS NULL OR ([interpretacion_sistema]='NO_EVALUABLE' OR [interpretacion_sistema]='ALTO' OR [interpretacion_sistema]='DENTRO_REFERENCIA' OR [interpretacion_sistema]='BAJO'))`

### `revisiones_laboratorio`

Revisión médica de una orden: conclusión y recomendaciones.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `orden_id` | uniqueidentifier | No | FK → ordenes_laboratorio.id | Referencia a ordenes_laboratorio (orden de laboratorio emitida por un médico o solicitada por el paciente) |
| `medico_id` | uniqueidentifier | No | FK → medicos.id | Referencia a medicos (perfil profesional del médico vinculado a su usuario (registro profesional)) |
| `cita_id` | uniqueidentifier | Sí | FK → citas.id | Referencia a citas (reserva de un horario por un paciente) |
| `estado` | varchar(25) | No | CHECK; DEFAULT 'PENDIENTE' | Estado del ciclo de vida del registro. Valores: COMPLETADA, PENDIENTE |
| `conclusion` | nvarchar(max) | Sí |  | Conclusion |
| `recomendaciones` | nvarchar(max) | Sí |  | Recomendaciones |
| `propuesta_id` | uniqueidentifier | Sí | FK → propuestas_clinicas.id | Referencia a propuestas_clinicas (propuesta de hallazgos generada al evaluar una orden) |
| `fecha_revision` | datetime2 | Sí |  | Fecha revision |
| `version_fila` | rowversion | No |  | Versión de fila (rowversion) que el motor incrementa en cada cambio; sirve para la concurrencia optimista y para la sincronización por watermark |

Restricciones CHECK:

- `CK_revisiones_estado`: `([estado]='COMPLETADA' OR [estado]='PENDIENTE')`

### `documentos_clinicos`

Metadatos de los informes PDF subidos (archivo en MongoDB GridFS o disco).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `paciente_id` | uniqueidentifier | No | FK → pacientes.id | Referencia a pacientes (perfil del paciente) |
| `orden_id` | uniqueidentifier | Sí | FK → ordenes_laboratorio.id | Referencia a ordenes_laboratorio (orden de laboratorio emitida por un médico o solicitada por el paciente) |
| `subido_por` | uniqueidentifier | No | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `tipo_documento` | varchar(40) | No |  | Tipo documento |
| `nombre_archivo` | nvarchar(255) | No |  | Nombre de archivo saneado |
| `proveedor_storage` | varchar(30) | No |  | Proveedor storage |
| `ruta_storage` | nvarchar(1000) | No |  | Ruta storage |
| `tipo_mime` | varchar(100) | Sí |  | Tipo mime |
| `hash_sha256` | char(64) | Sí |  | Hash sha256 |
| `tamano_bytes` | bigint | Sí | CHECK | Tamaño del archivo en bytes |
| `estado` | varchar(25) | No | DEFAULT 'PENDIENTE' | Estado del ciclo de vida del registro |
| `clasificacion` | varchar(30) | No | DEFAULT 'CONFIDENCIAL' | Clasificacion |
| `version_documento` | int | No | CHECK; DEFAULT 1 | Version documento |
| `creado_en` | datetime2 | No |  | Fecha y hora UTC de creación del registro |

Restricciones CHECK:

- `CK_documentos_tamano`: `([tamano_bytes] IS NULL OR [tamano_bytes]>=(0))`
- `CK_documentos_version`: `([version_documento]>=(1))`

## Historia clínica

### `historia_alergias`

Alergias del paciente con sustancia, severidad y estado de verificación.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `paciente_id` | uniqueidentifier | No | FK → pacientes.id | Referencia a pacientes (perfil del paciente) |
| `sustancia` | nvarchar(150) | No | CHECK | Sustancia |
| `categoria` | varchar(20) | No | CHECK | Categoria. Valores: OTRA, AMBIENTAL, LATEX, ALIMENTO, MEDICAMENTO |
| `reaccion` | nvarchar(300) | Sí |  | Reaccion |
| `severidad` | varchar(15) | No | CHECK | Severidad. Valores: DESCONOCIDA, GRAVE, MODERADA, LEVE |
| `estado` | varchar(10) | No | CHECK; DEFAULT 'ACTIVA' | Estado del ciclo de vida del registro. Valores: ERRONEA, RESUELTA, ACTIVA |
| `origen` | varchar(20) | No | CHECK | Origen. Valores: DECLARADA_PACIENTE, REGISTRADA_MEDICO |
| `verificada` | bit | No |  | Verificada |
| `verificada_por` | uniqueidentifier | Sí | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `verificada_en` | datetime2 | Sí |  | Fecha y hora UTC: verificada |
| `registrada_por` | uniqueidentifier | No | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `registrada_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC: registrada |
| `actualizada_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC: actualizada |
| `sustancia_codigo` | varchar(40) | Sí | FK → catalogo_sustancias_alergia.codigo | Referencia a catalogo_sustancias_alergia (catálogo de sustancias que causan alergias) |

Restricciones CHECK:

- `CK_alergias_categoria`: `([categoria]='OTRA' OR [categoria]='AMBIENTAL' OR [categoria]='LATEX' OR [categoria]='ALIMENTO' OR [categoria]='MEDICAMENTO')`
- `CK_alergias_estado`: `([estado]='ERRONEA' OR [estado]='RESUELTA' OR [estado]='ACTIVA')`
- `CK_alergias_origen`: `([origen]='DECLARADA_PACIENTE' OR [origen]='REGISTRADA_MEDICO')`
- `CK_alergias_severidad`: `([severidad]='DESCONOCIDA' OR [severidad]='GRAVE' OR [severidad]='MODERADA' OR [severidad]='LEVE')`
- `CK_alergias_sustancia`: `(len(ltrim(rtrim([sustancia])))>(0))`
- `CK_alergias_verificacion`: `([verificada]=(1) AND [verificada_por] IS NOT NULL AND [verificada_en] IS NOT NULL OR [verificada]=(0) AND [verificada_por] IS NULL AND [verificada_en] IS NULL AND [origen]='DECLARADA_PACIENTE')`

### `historia_antecedentes`

Antecedentes personales, familiares y quirúrgicos.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `paciente_id` | uniqueidentifier | No | FK → pacientes.id | Referencia a pacientes (perfil del paciente) |
| `tipo` | varchar(12) | No | CHECK | Tipo o clasificación del registro. Valores: QUIRURGICO, FAMILIAR, PERSONAL |
| `descripcion` | nvarchar(500) | No | CHECK | Descripción en texto libre |
| `parentesco` | nvarchar(50) | Sí |  | Parentesco |
| `cie11` | varchar(20) | Sí | FK → catalogo_cie11.codigo | Referencia a catalogo_cie11 (subconjunto del catálogo cie-11 usado para codificar problemas) |
| `estado` | varchar(10) | No | CHECK; DEFAULT 'ACTIVO' | Estado del ciclo de vida del registro. Valores: ERRONEO, RESUELTO, ACTIVO |
| `origen` | varchar(20) | No | CHECK | Origen. Valores: DECLARADA_PACIENTE, REGISTRADA_MEDICO |
| `verificada` | bit | No |  | Verificada |
| `verificada_por` | uniqueidentifier | Sí | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `verificada_en` | datetime2 | Sí |  | Fecha y hora UTC: verificada |
| `registrada_por` | uniqueidentifier | No | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `registrada_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC: registrada |
| `actualizada_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC: actualizada |

Restricciones CHECK:

- `CK_antecedentes_descripcion`: `(len(ltrim(rtrim([descripcion])))>(0))`
- `CK_antecedentes_estado`: `([estado]='ERRONEO' OR [estado]='RESUELTO' OR [estado]='ACTIVO')`
- `CK_antecedentes_origen`: `([origen]='DECLARADA_PACIENTE' OR [origen]='REGISTRADA_MEDICO')`
- `CK_antecedentes_parentesco`: `([tipo]<>'FAMILIAR' OR len(ltrim(rtrim([parentesco])))>(0))`
- `CK_antecedentes_tipo`: `([tipo]='QUIRURGICO' OR [tipo]='FAMILIAR' OR [tipo]='PERSONAL')`
- `CK_antecedentes_verificacion`: `([verificada]=(1) AND [verificada_por] IS NOT NULL AND [verificada_en] IS NOT NULL OR [verificada]=(0) AND [verificada_por] IS NULL AND [verificada_en] IS NULL AND [origen]='DECLARADA_PACIENTE')`

### `historia_medicacion`

Medicación habitual del paciente.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `paciente_id` | uniqueidentifier | No | FK → pacientes.id | Referencia a pacientes (perfil del paciente) |
| `medicamento` | nvarchar(150) | No | CHECK | Medicamento |
| `dosis` | nvarchar(80) | Sí |  | Dosis |
| `frecuencia` | nvarchar(80) | Sí |  | Frecuencia |
| `inicio` | date | Sí |  | Inicio |
| `estado` | varchar(12) | No | CHECK; DEFAULT 'ACTIVA' | Estado del ciclo de vida del registro. Valores: ERRONEA, SUSPENDIDA, ACTIVA |
| `origen` | varchar(20) | No | CHECK | Origen. Valores: DECLARADA_PACIENTE, REGISTRADA_MEDICO |
| `verificada` | bit | No |  | Verificada |
| `verificada_por` | uniqueidentifier | Sí | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `verificada_en` | datetime2 | Sí |  | Fecha y hora UTC: verificada |
| `registrada_por` | uniqueidentifier | No | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `registrada_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC: registrada |
| `actualizada_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC: actualizada |

Restricciones CHECK:

- `CK_medicacion_estado`: `([estado]='ERRONEA' OR [estado]='SUSPENDIDA' OR [estado]='ACTIVA')`
- `CK_medicacion_medicamento`: `(len(ltrim(rtrim([medicamento])))>(0))`
- `CK_medicacion_origen`: `([origen]='DECLARADA_PACIENTE' OR [origen]='REGISTRADA_MEDICO')`
- `CK_medicacion_verificacion`: `([verificada]=(1) AND [verificada_por] IS NOT NULL AND [verificada_en] IS NOT NULL OR [verificada]=(0) AND [verificada_por] IS NULL AND [verificada_en] IS NULL AND [origen]='DECLARADA_PACIENTE')`

### `historia_problemas`

Problemas de salud codificados con CIE-11.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `paciente_id` | uniqueidentifier | No | FK → pacientes.id | Referencia a pacientes (perfil del paciente) |
| `descripcion` | nvarchar(300) | No | CHECK | Descripción en texto libre |
| `cie11` | varchar(20) | Sí | FK → catalogo_cie11.codigo | Referencia a catalogo_cie11 (subconjunto del catálogo cie-11 usado para codificar problemas) |
| `inicio` | date | Sí |  | Inicio |
| `estado` | varchar(10) | No | CHECK; DEFAULT 'ACTIVO' | Estado del ciclo de vida del registro. Valores: ERRONEO, RESUELTO, ACTIVO |
| `origen` | varchar(20) | No | CHECK | Origen. Valores: DECLARADA_PACIENTE, REGISTRADA_MEDICO |
| `verificada` | bit | No |  | Verificada |
| `verificada_por` | uniqueidentifier | Sí | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `verificada_en` | datetime2 | Sí |  | Fecha y hora UTC: verificada |
| `registrada_por` | uniqueidentifier | No | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `registrada_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC: registrada |
| `actualizada_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC: actualizada |

Restricciones CHECK:

- `CK_problemas_descripcion`: `(len(ltrim(rtrim([descripcion])))>(0))`
- `CK_problemas_estado`: `([estado]='ERRONEO' OR [estado]='RESUELTO' OR [estado]='ACTIVO')`
- `CK_problemas_origen`: `([origen]='DECLARADA_PACIENTE' OR [origen]='REGISTRADA_MEDICO')`
- `CK_problemas_verificacion`: `([verificada]=(1) AND [verificada_por] IS NOT NULL AND [verificada_en] IS NOT NULL OR [verificada]=(0) AND [verificada_por] IS NULL AND [verificada_en] IS NULL AND [origen]='DECLARADA_PACIENTE')`

### `historia_vacunas`

Vacunas aplicadas.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `paciente_id` | uniqueidentifier | No | FK → pacientes.id | Referencia a pacientes (perfil del paciente) |
| `vacuna` | nvarchar(120) | No | CHECK | Vacuna |
| `dosis_numero` | tinyint | No | CHECK | Dosis numero |
| `fecha` | date | No |  | Fecha |
| `lote` | nvarchar(40) | Sí |  | Lote |
| `estado` | varchar(10) | No | CHECK; DEFAULT 'ACTIVA' | Estado del ciclo de vida del registro. Valores: ERRONEA, ACTIVA |
| `origen` | varchar(20) | No | CHECK | Origen. Valores: DECLARADA_PACIENTE, REGISTRADA_MEDICO |
| `verificada` | bit | No |  | Verificada |
| `verificada_por` | uniqueidentifier | Sí | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `verificada_en` | datetime2 | Sí |  | Fecha y hora UTC: verificada |
| `registrada_por` | uniqueidentifier | No | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `registrada_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC: registrada |
| `vacuna_codigo` | varchar(40) | Sí | FK → catalogo_vacunas.codigo | Referencia a catalogo_vacunas (catálogo de vacunas) |

Restricciones CHECK:

- `CK_vacunas_dosis`: `([dosis_numero]>=(1) AND [dosis_numero]<=(10))`
- `CK_vacunas_estado`: `([estado]='ERRONEA' OR [estado]='ACTIVA')`
- `CK_vacunas_origen`: `([origen]='DECLARADA_PACIENTE' OR [origen]='REGISTRADA_MEDICO')`
- `CK_vacunas_vacuna`: `(len(ltrim(rtrim([vacuna])))>(0))`
- `CK_vacunas_verificacion`: `([verificada]=(1) AND [verificada_por] IS NOT NULL AND [verificada_en] IS NOT NULL OR [verificada]=(0) AND [verificada_por] IS NULL AND [verificada_en] IS NULL AND [origen]='DECLARADA_PACIENTE')`

### `historia_signos_vitales`

Signos vitales registrados en las consultas.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `paciente_id` | uniqueidentifier | No | FK → pacientes.id | Referencia a pacientes (perfil del paciente) |
| `cita_id` | uniqueidentifier | No | FK → citas.id | Referencia a citas (reserva de un horario por un paciente) |
| `corrige_a` | uniqueidentifier | Sí | FK → historia_signos_vitales.id | Referencia a historia_signos_vitales (signos vitales registrados en las consultas) |
| `motivo_correccion` | nvarchar(500) | Sí |  | Motivo correccion |
| `peso_kg` | decimal(5,1) | Sí | CHECK | Peso kg |
| `talla_cm` | decimal(5,1) | Sí | CHECK | Talla cm |
| `pa_sistolica` | smallint | Sí | CHECK | Pa sistolica |
| `pa_diastolica` | smallint | Sí | CHECK | Pa diastolica |
| `frecuencia_cardiaca` | smallint | Sí | CHECK | Frecuencia cardiaca |
| `temperatura_c` | decimal(4,1) | Sí | CHECK | Temperatura c |
| `saturacion` | smallint | Sí | CHECK | Saturacion |
| `registrada_por` | uniqueidentifier | No | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `registrada_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC: registrada |

Restricciones CHECK:

- `CK_vitales_alguna`: `([peso_kg] IS NOT NULL OR [talla_cm] IS NOT NULL OR [pa_sistolica] IS NOT NULL OR [pa_diastolica] IS NOT NULL OR [frecuencia_cardiaca] IS NOT NULL OR [temperatura_c] IS NOT NULL OR [saturacion] IS NOT NULL)`
- `CK_vitales_correccion`: `([corrige_a] IS NULL OR len(ltrim(rtrim([motivo_correccion])))>(0))`
- `CK_vitales_diastolica`: `([pa_diastolica] IS NULL OR [pa_diastolica]>=(30) AND [pa_diastolica]<=(160))`
- `CK_vitales_fc`: `([frecuencia_cardiaca] IS NULL OR [frecuencia_cardiaca]>=(20) AND [frecuencia_cardiaca]<=(250))`
- `CK_vitales_peso`: `([peso_kg] IS NULL OR [peso_kg]>=(0.5) AND [peso_kg]<=(300))`
- `CK_vitales_saturacion`: `([saturacion] IS NULL OR [saturacion]>=(50) AND [saturacion]<=(100))`
- `CK_vitales_sistolica`: `([pa_sistolica] IS NULL OR [pa_sistolica]>=(50) AND [pa_sistolica]<=(260))`
- `CK_vitales_talla`: `([talla_cm] IS NULL OR [talla_cm]>=(30) AND [talla_cm]<=(250))`
- `CK_vitales_temperatura`: `([temperatura_c] IS NULL OR [temperatura_c]>=(30) AND [temperatura_c]<=(45))`

### `historia_eventos`

Bitácora inmutable de los cambios de la historia clínica.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | bigint | No | PK; IDENTITY | Identificador numérico del registro |
| `paciente_id` | uniqueidentifier | No | FK → pacientes.id | Referencia a pacientes (perfil del paciente) |
| `entidad` | varchar(40) | No |  | Entidad |
| `entidad_id` | uniqueidentifier | No |  | Entidad id |
| `accion` | varchar(20) | No |  | Acción realizada |
| `actor_usuario_id` | uniqueidentifier | No | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `motivo` | nvarchar(500) | Sí |  | Motivo indicado por el usuario |
| `antes` | nvarchar(max) | Sí |  | Antes |
| `despues` | nvarchar(max) | Sí |  | Despues |
| `ocurrido_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC: ocurrido |

Triggers: `TR_historia_eventos_inmutable` (inmutabilidad)

### `catalogo_cie11`

Subconjunto del catálogo CIE-11 usado para codificar problemas.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `codigo` | varchar(20) | No | PK | Código único y estable del registro |
| `titulo` | nvarchar(300) | No | CHECK | Titulo |
| `activo` | bit | No | DEFAULT 1 | Indica si el registro está activo (1) o desactivado (0) |

Restricciones CHECK:

- `CK_cie11_titulo`: `(len(ltrim(rtrim([titulo])))>(0))`

### `catalogo_vacunas`

Catálogo de vacunas.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `codigo` | varchar(40) | No | PK | Código único y estable del registro |
| `nombre` | nvarchar(120) | No | CHECK | Nombre |
| `activo` | bit | No | DEFAULT 1 | Indica si el registro está activo (1) o desactivado (0) |

Restricciones CHECK:

- `CK_vacunas_cat_nombre`: `(len(ltrim(rtrim([nombre])))>(0))`

### `catalogo_sustancias_alergia`

Catálogo de sustancias que causan alergias.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `codigo` | varchar(40) | No | PK | Código único y estable del registro |
| `nombre` | nvarchar(150) | No | CHECK | Nombre |
| `categoria` | varchar(20) | No | CHECK | Categoria. Valores: OTRA, AMBIENTAL, LATEX, ALIMENTO, MEDICAMENTO |
| `activo` | bit | No | DEFAULT 1 | Indica si el registro está activo (1) o desactivado (0) |

Restricciones CHECK:

- `CK_sustancias_categoria`: `([categoria]='OTRA' OR [categoria]='AMBIENTAL' OR [categoria]='LATEX' OR [categoria]='ALIMENTO' OR [categoria]='MEDICAMENTO')`
- `CK_sustancias_nombre`: `(len(ltrim(rtrim([nombre])))>(0))`

## Facturación y pagos

### `facturas`

Factura de una cita, con número único, total, moneda y estado.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `paciente_id` | uniqueidentifier | No | FK → pacientes.id | Referencia a pacientes (perfil del paciente) |
| `cita_id` | uniqueidentifier | Sí | FK → citas.id; único filtrado UX_facturas_cita | Referencia a citas (reserva de un horario por un paciente) |
| `numero_factura` | varchar(50) | Sí | único filtrado UX_facturas_numero | Numero factura |
| `subtotal` | decimal(18,2) | No |  | Importe antes de impuestos |
| `impuestos` | decimal(18,2) | No | DEFAULT 0 | Impuestos |
| `total` | decimal(18,2) | No |  | Importe total |
| `moneda` | char(3) | No | DEFAULT 'USD' | Código ISO 4217 de la moneda (por ejemplo USD) |
| `estado` | varchar(25) | No | CHECK; DEFAULT 'PENDIENTE' | Estado del ciclo de vida del registro. Valores: REEMBOLSADA, ANULADA, PAGADA, PENDIENTE |
| `emitida_en` | datetime2 | Sí |  | Fecha y hora UTC: emitida |
| `creada_en` | datetime2 | No |  | Fecha y hora UTC: creada |
| `version_fila` | rowversion | No |  | Versión de fila (rowversion) que el motor incrementa en cada cambio; sirve para la concurrencia optimista y para la sincronización por watermark |

Restricciones CHECK:

- `CK_facturas_estado`: `([estado]='REEMBOLSADA' OR [estado]='ANULADA' OR [estado]='PAGADA' OR [estado]='PENDIENTE')`
- `CK_facturas_montos`: `([subtotal]>=(0) AND [impuestos]>=(0) AND [total]>=(0))`
- `CK_facturas_total`: `([total]=([subtotal]+[impuestos]))`

Índices únicos:

- `UX_facturas_cita` (cita_id) WHERE `([cita_id] IS NOT NULL)`
- `UX_facturas_numero` (numero_factura) WHERE `([numero_factura] IS NOT NULL)`

### `facturas_detalle`

Líneas de la factura con el precio histórico de cada servicio.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `factura_id` | uniqueidentifier | No | FK → facturas.id | Referencia a facturas (factura de una cita) |
| `servicio_id` | uniqueidentifier | Sí | FK → servicios_medicos.id | Referencia a servicios_medicos (catálogo de servicios con precio) |
| `descripcion` | nvarchar(300) | No |  | Descripción en texto libre |
| `cantidad` | int | No | CHECK; DEFAULT 1 | Cantidad |
| `precio_unitario` | decimal(18,2) | No |  | Precio unitario histórico en el momento de facturar |
| `subtotal` | decimal(18,2) | No |  | Importe antes de impuestos |

Restricciones CHECK:

- `CK_facturas_detalle_cantidad`: `([cantidad]>(0))`
- `CK_facturas_detalle_montos`: `([precio_unitario]>=(0) AND [subtotal]>=(0))`
- `CK_facturas_detalle_subtotal`: `([subtotal]=[cantidad]*[precio_unitario])`

### `pagos`

Intento de pago con Stripe para una factura, con clave de idempotencia y estado.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `factura_id` | uniqueidentifier | No | FK → facturas.id; único filtrado UX_pagos_factura_pendiente | Referencia a facturas (factura de una cita) |
| `proveedor` | varchar(25) | No | DEFAULT 'STRIPE' | Proveedor |
| `stripe_payment_intent_id` | varchar(255) | Sí | único filtrado UX_pagos_payment_intent | Identificador del PaymentIntent de Stripe |
| `stripe_checkout_session_id` | varchar(255) | Sí | único filtrado UX_pagos_checkout_session | Identificador de la sesión de Checkout de Stripe |
| `clave_idempotencia` | varchar(100) | No | UNIQUE | Clave de idempotencia enviada por el cliente; evita duplicados por reintentos |
| `monto` | decimal(18,2) | No | CHECK | Monto en la moneda indicada (decimal sin redondeo de punto flotante) |
| `moneda` | char(3) | No | DEFAULT 'USD' | Código ISO 4217 de la moneda (por ejemplo USD) |
| `estado` | varchar(25) | No | CHECK; DEFAULT 'PENDIENTE' | Estado del ciclo de vida del registro. Valores: CANCELADO, RECHAZADO, CONFIRMADO, PENDIENTE |
| `creado_en` | datetime2 | No |  | Fecha y hora UTC de creación del registro |
| `pagado_en` | datetime2 | Sí |  | Fecha y hora UTC: pagado |
| `version_fila` | rowversion | No |  | Versión de fila (rowversion) que el motor incrementa en cada cambio; sirve para la concurrencia optimista y para la sincronización por watermark |
| `reintentos_realizados` | int | No | CHECK; DEFAULT 0 | Reintentos realizados |
| `reintentos_agotados` | bit | No | DEFAULT 0 | Reintentos agotados |
| `ultimo_error_codigo` | varchar(100) | Sí |  | Ultimo error codigo |
| `proximo_reintento_en` | datetime2 | Sí |  | Fecha y hora UTC: proximo reintento |

Restricciones CHECK:

- `CK_pagos_estado`: `([estado]='CANCELADO' OR [estado]='RECHAZADO' OR [estado]='CONFIRMADO' OR [estado]='PENDIENTE')`
- `CK_pagos_monto`: `([monto]>(0))`
- `CK_pagos_reintentos_rango`: `([reintentos_realizados]>=(0) AND [reintentos_realizados]<=(5))`

Índices únicos:

- `UX_pagos_checkout_session` (stripe_checkout_session_id) WHERE `([stripe_checkout_session_id] IS NOT NULL)`
- `UX_pagos_factura_pendiente` (factura_id) WHERE `([estado]='PENDIENTE')`
- `UX_pagos_payment_intent` (stripe_payment_intent_id) WHERE `([stripe_payment_intent_id] IS NOT NULL)`

### `reembolsos`

Reembolsos de pagos confirmados, conciliados con Stripe.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `pago_id` | uniqueidentifier | No | FK → pagos.id | Referencia a pagos (intento de pago con stripe para una factura) |
| `stripe_refund_id` | varchar(255) | Sí | único filtrado UX_reembolsos_stripe_refund | Stripe refund id |
| `monto` | decimal(18,2) | No | CHECK | Monto en la moneda indicada (decimal sin redondeo de punto flotante) |
| `estado` | varchar(25) | No | CHECK; DEFAULT 'PENDIENTE' | Estado del ciclo de vida del registro. Valores: FALLIDO, PROCESADO, PENDIENTE |
| `motivo` | nvarchar(500) | Sí |  | Motivo indicado por el usuario |
| `solicitado_en` | datetime2 | No |  | Fecha y hora UTC: solicitado |
| `procesado_en` | datetime2 | Sí |  | Fecha y hora UTC del procesamiento |

Restricciones CHECK:

- `CK_reembolsos_estado`: `([estado]='FALLIDO' OR [estado]='PROCESADO' OR [estado]='PENDIENTE')`
- `CK_reembolsos_monto`: `([monto]>(0))`

Índices únicos:

- `UX_reembolsos_stripe_refund` (stripe_refund_id) WHERE `([stripe_refund_id] IS NOT NULL)`

### `stripe_eventos`

Eventos de webhook de Stripe recibidos, únicos por identificador (deduplicación).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `stripe_event_id` | varchar(255) | No | UNIQUE | Identificador del evento de Stripe (único: deduplicación de webhooks) |
| `tipo_evento` | varchar(120) | No |  | Tipo de evento |
| `estado` | varchar(25) | No | CHECK; DEFAULT 'PENDIENTE' | Estado del ciclo de vida del registro. Valores: IGNORADO, FALLIDO, PROCESADO, PENDIENTE |
| `intentos` | int | No | CHECK; DEFAULT 0 | Número de intentos realizados |
| `recibido_en` | datetime2 | No |  | Fecha y hora UTC de recepción |
| `procesado_en` | datetime2 | Sí |  | Fecha y hora UTC del procesamiento |
| `error_detalle` | nvarchar(1000) | Sí |  | Error detalle |

Restricciones CHECK:

- `CK_stripe_eventos_estado`: `([estado]='IGNORADO' OR [estado]='FALLIDO' OR [estado]='PROCESADO' OR [estado]='PENDIENTE')`
- `CK_stripe_eventos_intentos`: `([intentos]>=(0))`

### `stripe_clientes`

Relación entre el paciente y su cliente de Stripe (tarjetas guardadas).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `usuario_id` | uniqueidentifier | No | PK; FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `stripe_customer_id` | varchar(255) | No | UNIQUE | Identificador del cliente en Stripe |
| `creado_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC de creación del registro |

## Sincronización y notificaciones

### `eventos_outbox`

Eventos de dominio escritos en la misma transacción que el cambio de negocio.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `agregado_tipo` | varchar(80) | No | UNIQUE (agregado_tipo, agregado_id, version_agregado) | Tipo de agregado de dominio (cita, usuario, pago…) |
| `agregado_id` | uniqueidentifier | No | UNIQUE (agregado_tipo, agregado_id, version_agregado) | Identificador del agregado de dominio |
| `tipo_evento` | varchar(120) | No |  | Tipo de evento |
| `payload` | nvarchar(max) | No | CHECK | Contenido del evento en formato JSON |
| `version_evento` | int | No | DEFAULT 1 | Version evento |
| `version_agregado` | bigint | No | UNIQUE (agregado_tipo, agregado_id, version_agregado); CHECK | Versión del agregado; ordena los eventos de una misma entidad |
| `correlation_id` | uniqueidentifier | Sí |  | Identificador de correlación de la petición HTTP que originó el registro |
| `creado_en` | datetime2 | No |  | Fecha y hora UTC de creación del registro |
| `expira_en` | datetime2 | Sí |  | Fecha y hora UTC de expiración |

Restricciones CHECK:

- `CK_outbox_payload_json`: `(isjson([payload])=(1))`
- `CK_outbox_version_agregado`: `([version_agregado]>=(1))`

### `destinos_sincronizacion`

Destinos de replicación: SUPABASE, MONGODB, NOTIFICACIONES (y KAFKA inactivo).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | int | No | PK; IDENTITY | Identificador numérico del registro |
| `codigo` | varchar(40) | No | UNIQUE | Código único y estable del registro |
| `activo` | bit | No | DEFAULT 1 | Indica si el registro está activo (1) o desactivado (0) |

### `entregas_eventos`

Estado de entrega de cada evento a cada destino, con arriendo y reintentos.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `evento_id` | uniqueidentifier | No | FK → eventos_outbox.id; UNIQUE (evento_id, destino_id) | Referencia a eventos_outbox (eventos de dominio escritos en la misma transacción que el cambio de negocio) |
| `destino_id` | int | No | FK → destinos_sincronizacion.id; UNIQUE (evento_id, destino_id) | Referencia a destinos_sincronizacion (destinos de replicación) |
| `estado` | varchar(25) | No | CHECK; DEFAULT 'PENDIENTE' | Estado del ciclo de vida del registro. Valores: ERROR_PERMANENTE, ERROR_TEMPORAL, ENTREGADO, PENDIENTE |
| `intentos` | int | No | CHECK; DEFAULT 0 | Número de intentos realizados |
| `proximo_intento` | datetime2 | Sí |  | Fecha y hora UTC del siguiente reintento |
| `bloqueado_hasta` | datetime2 | Sí |  | Fin del arriendo: hasta cuándo un proceso tiene reservada la fila |
| `ultimo_error` | nvarchar(2000) | Sí |  | Nombre corto del último error (nunca mensajes con secretos) |
| `entregado_en` | datetime2 | Sí |  | Fecha y hora UTC de la entrega exitosa |

Restricciones CHECK:

- `CK_entregas_estado`: `([estado]='ERROR_PERMANENTE' OR [estado]='ERROR_TEMPORAL' OR [estado]='ENTREGADO' OR [estado]='PENDIENTE')`
- `CK_entregas_intentos`: `([intentos]>=(0))`

### `sincronizacion_inbox`

Bandeja de entrada para eventos recibidos de sistemas externos.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `sistema_origen` | varchar(40) | No | UNIQUE (sistema_origen, evento_externo_id) | Sistema origen |
| `evento_externo_id` | varchar(150) | No | UNIQUE (sistema_origen, evento_externo_id) | Evento externo id |
| `tipo_evento` | varchar(120) | No |  | Tipo de evento |
| `estado` | varchar(25) | No | CHECK; DEFAULT 'PENDIENTE' | Estado del ciclo de vida del registro. Valores: IGNORADO, FALLIDO, PROCESADO, PENDIENTE |
| `recibido_en` | datetime2 | No |  | Fecha y hora UTC de recepción |
| `procesado_en` | datetime2 | Sí |  | Fecha y hora UTC del procesamiento |
| `error_detalle` | nvarchar(1000) | Sí |  | Error detalle |

Restricciones CHECK:

- `CK_inbox_estado`: `([estado]='IGNORADO' OR [estado]='FALLIDO' OR [estado]='PROCESADO' OR [estado]='PENDIENTE')`

### `sincronizacion_watermarks`

Última versión de fila (rowversion) sincronizada por tabla de origen.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `tabla` | nvarchar(128) | No | PK | Tabla |
| `ultima_version` | bigint | No | CHECK; DEFAULT 0 | Último rowversion sincronizado |
| `actualizado_en` | datetime2 | No | DEFAULT sysutcdatetime | Fecha y hora UTC de la última actualización |

Restricciones CHECK:

- `CK_sincronizacion_watermarks_version`: `([ultima_version]>=(0))`

### `notificaciones`

Correos por enviar, con plantilla, destinatario y clave idempotente.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `usuario_id` | uniqueidentifier | Sí | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `evento_origen_id` | uniqueidentifier | Sí | FK → eventos_outbox.id | Referencia a eventos_outbox (eventos de dominio escritos en la misma transacción que el cambio de negocio) |
| `tipo` | varchar(80) | No |  | Tipo o clasificación del registro |
| `destinatario` | nvarchar(255) | No |  | Correo del destinatario |
| `estado` | varchar(25) | No | CHECK; DEFAULT 'PENDIENTE' | Estado del ciclo de vida del registro. Valores: CANCELADA, FALLIDA, ENVIADA, PENDIENTE |
| `clave_idempotencia` | varchar(150) | No | UNIQUE | Clave de idempotencia enviada por el cliente; evita duplicados por reintentos |
| `numero_intentos` | int | No | CHECK; DEFAULT 0 | Numero intentos |
| `siguiente_intento_en` | datetime2 | Sí |  | Fecha y hora UTC: siguiente intento |
| `ultimo_error_codigo` | varchar(100) | Sí |  | Ultimo error codigo |
| `id_mensaje_externo` | varchar(255) | Sí |  | Id mensaje externo |
| `programada_en` | datetime2 | Sí |  | Fecha y hora UTC: programada |
| `enviada_en` | datetime2 | Sí |  | Fecha y hora UTC: enviada |
| `creada_en` | datetime2 | No |  | Fecha y hora UTC: creada |
| `version_fila` | rowversion | No |  | Versión de fila (rowversion) que el motor incrementa en cada cambio; sirve para la concurrencia optimista y para la sincronización por watermark |

Restricciones CHECK:

- `CK_notificaciones_estado`: `([estado]='CANCELADA' OR [estado]='FALLIDA' OR [estado]='ENVIADA' OR [estado]='PENDIENTE')`
- `CK_notificaciones_intentos`: `([numero_intentos]>=(0))`

### `notificacion_intentos`

Cada intento de envío de un correo a Brevo y su resultado.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `notificacion_id` | uniqueidentifier | No | FK → notificaciones.id; UNIQUE (notificacion_id, numero_intento) | Referencia a notificaciones (correos por enviar) |
| `numero_intento` | int | No | UNIQUE (notificacion_id, numero_intento); CHECK | Numero intento |
| `estado` | varchar(25) | No | CHECK | Estado del ciclo de vida del registro. Valores: INCIERTO, ERROR_PERMANENTE, ERROR_TEMPORAL, ACEPTADO, INICIADO |
| `codigo_respuesta` | varchar(30) | Sí |  | Codigo respuesta |
| `codigo_error` | varchar(100) | Sí |  | Codigo error |
| `descripcion_error` | nvarchar(500) | Sí |  | Descripcion error |
| `id_mensaje_externo` | varchar(255) | Sí |  | Id mensaje externo |
| `iniciado_en` | datetime2 | No |  | Fecha y hora UTC: iniciado |
| `finalizado_en` | datetime2 | Sí |  | Fecha y hora UTC: finalizado |

Restricciones CHECK:

- `CK_notif_intentos_estado`: `([estado]='INCIERTO' OR [estado]='ERROR_PERMANENTE' OR [estado]='ERROR_TEMPORAL' OR [estado]='ACEPTADO' OR [estado]='INICIADO')`
- `CK_notif_intentos_numero`: `([numero_intento]>=(1))`

### `notificacion_eventos`

Eventos de entrega informados por Brevo (aceptado, entregado, rebotado).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `notificacion_id` | uniqueidentifier | No | FK → notificaciones.id | Referencia a notificaciones (correos por enviar) |
| `intento_id` | uniqueidentifier | Sí | FK → notificacion_intentos.id | Referencia a notificacion_intentos (cada intento de envío de un correo a brevo y su resultado) |
| `clave_deduplicacion` | varchar(150) | No | UNIQUE | Clave deduplicacion |
| `id_evento_externo` | varchar(255) | Sí |  | Id evento externo |
| `tipo_evento` | varchar(40) | No | CHECK | Tipo de evento. Valores: DIFERIDO, RECHAZADO, REBOTADO, ENTREGADO, ACEPTADO |
| `codigo_error` | varchar(100) | Sí |  | Codigo error |
| `descripcion_error` | nvarchar(500) | Sí |  | Descripcion error |
| `huella_payload` | char(64) | Sí |  | Huella payload |
| `ocurrido_en` | datetime2 | No |  | Fecha y hora UTC: ocurrido |
| `recibido_en` | datetime2 | No |  | Fecha y hora UTC de recepción |

Restricciones CHECK:

- `CK_notif_eventos_tipo`: `([tipo_evento]='DIFERIDO' OR [tipo_evento]='RECHAZADO' OR [tipo_evento]='REBOTADO' OR [tipo_evento]='ENTREGADO' OR [tipo_evento]='ACEPTADO')`

## Conocimiento clínico y propuestas

### `conocimiento_fuentes`

Fuentes bibliográficas o institucionales del conocimiento clínico (OMS, guías, PubMed).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `codigo` | varchar(60) | No | UNIQUE | Código único y estable del registro |
| `nombre` | nvarchar(200) | No |  | Nombre |
| `organizacion` | nvarchar(200) | Sí |  | Organizacion |
| `url` | nvarchar(1000) | Sí |  | Url |
| `identificador_publicacion` | varchar(120) | Sí |  | Identificador publicacion |
| `version_publicacion` | varchar(80) | Sí |  | Version publicacion |
| `fecha_publicacion` | date | Sí |  | Fecha publicacion |
| `fecha_consulta` | datetime2 | Sí |  | Fecha consulta |
| `licencia` | nvarchar(300) | Sí |  | Licencia |
| `vigente` | bit | No | DEFAULT 1 | Vigente |

### `conocimiento_analitos`

Analitos con código LOINC, unidad y tipo de valor.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `codigo_loinc` | varchar(30) | Sí | único filtrado UX_analitos_loinc | Código LOINC del analito |
| `nombre` | nvarchar(150) | No |  | Nombre |
| `descripcion` | nvarchar(1500) | Sí |  | Descripción en texto libre |
| `unidad_canonica` | varchar(40) | Sí |  | Unidad canonica |
| `tipo_valor` | varchar(20) | No | CHECK | Tipo valor. Valores: CODIFICADO, TEXTO, NUMERICO |
| `activo` | bit | No | DEFAULT 1 | Indica si el registro está activo (1) o desactivado (0) |
| `creado_en` | datetime2 | No |  | Fecha y hora UTC de creación del registro |
| `actualizado_en` | datetime2 | No |  | Fecha y hora UTC de la última actualización |

Restricciones CHECK:

- `CK_analitos_tipo_valor`: `([tipo_valor]='CODIFICADO' OR [tipo_valor]='TEXTO' OR [tipo_valor]='NUMERICO')`

Índices únicos:

- `UX_analitos_loinc` (codigo_loinc) WHERE `([codigo_loinc] IS NOT NULL)`

### `conocimiento_pruebas_analitos`

Analitos que componen cada tipo de prueba.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `tipo_prueba_id` | uniqueidentifier | No | PK; FK → tipos_prueba_laboratorio.id | Referencia a tipos_prueba_laboratorio (catálogo de pruebas de laboratorio (biometría) |
| `analito_id` | uniqueidentifier | No | PK; FK → conocimiento_analitos.id | Referencia a conocimiento_analitos (analitos con código loinc) |
| `obligatorio` | bit | No | DEFAULT 1 | Obligatorio |
| `orden_presentacion` | int | Sí |  | Orden presentacion |

### `conocimiento_referencias`

Rangos de referencia por analito, sexo, edad y embarazo, con validación médica.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK; UNIQUE (id, version) | Identificador único (UUID) del registro |
| `analito_id` | uniqueidentifier | No | FK → conocimiento_analitos.id | Referencia a conocimiento_analitos (analitos con código loinc) |
| `fuente_id` | uniqueidentifier | No | FK → conocimiento_fuentes.id | Referencia a conocimiento_fuentes (fuentes bibliográficas o institucionales del conocimiento clínico (oms) |
| `version` | int | No | UNIQUE (id, version); CHECK | Número de versión |
| `unidad` | varchar(40) | No |  | Unidad de medida (UCUM) |
| `sexo_aplicable` | varchar(30) | Sí |  | Sexo aplicable |
| `edad_min_dias` | int | Sí |  | Edad min dias |
| `edad_max_dias` | int | Sí |  | Edad max dias |
| `tipo_muestra` | varchar(80) | Sí |  | Tipo muestra |
| `metodo_analitico` | nvarchar(150) | Sí |  | Metodo analitico |
| `contexto` | varchar(100) | Sí |  | Contexto |
| `referencia_min` | decimal(18,6) | Sí |  | Duración en minutos: referencia |
| `referencia_max` | decimal(18,6) | Sí |  | Referencia max |
| `valor_texto_esperado` | nvarchar(150) | Sí |  | Valor texto esperado |
| `fecha_inicio` | date | No |  | Fecha de inicio |
| `fecha_fin` | date | Sí |  | Fecha de fin |
| `estado` | varchar(20) | No | CHECK; DEFAULT 'BORRADOR' | Estado del ciclo de vida del registro. Valores: RETIRADA, VALIDADA, BORRADOR |
| `validado_por` | uniqueidentifier | Sí | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `validado_en` | datetime2 | Sí |  | Fecha y hora UTC de la validación |

Restricciones CHECK:

- `CK_referencias_edad`: `([edad_min_dias] IS NULL OR [edad_max_dias] IS NULL OR [edad_min_dias]<=[edad_max_dias])`
- `CK_referencias_estado`: `([estado]='RETIRADA' OR [estado]='VALIDADA' OR [estado]='BORRADOR')`
- `CK_referencias_fechas`: `([fecha_fin] IS NULL OR [fecha_fin]>=[fecha_inicio])`
- `CK_referencias_rango`: `([referencia_min] IS NULL OR [referencia_max] IS NULL OR [referencia_min]<=[referencia_max])`
- `CK_referencias_validada_completa`: `([estado]<>'VALIDADA' OR [validado_por] IS NOT NULL AND [validado_en] IS NOT NULL)`
- `CK_referencias_version`: `([version]>=(1))`

### `conocimiento_reglas`

Reglas clínicas versionadas (anemia, ferropenia, diabetes) con su estado.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK; UNIQUE (id, version) | Identificador único (UUID) del registro |
| `codigo` | varchar(80) | No | UNIQUE (codigo, version) | Código único y estable del registro |
| `version` | int | No | UNIQUE (codigo, version); UNIQUE (id, version); CHECK | Número de versión |
| `nombre` | nvarchar(200) | No |  | Nombre |
| `descripcion` | nvarchar(1500) | Sí |  | Descripción en texto libre |
| `tipo` | varchar(30) | No | CHECK | Tipo o clasificación del registro. Valores: ALERTA, HIPOTESIS, HALLAZGO |
| `codigo_diagnostico` | varchar(40) | Sí |  | Codigo diagnostico |
| `expresion_logica` | varchar(20) | No | CHECK; DEFAULT 'TODOS' | Expresion logica. Valores: CUALQUIERA, TODOS |
| `mensaje_propuesto` | nvarchar(2000) | No |  | Mensaje propuesto |
| `prioridad` | varchar(25) | No | DEFAULT 'INFORMATIVA' | Prioridad de la orden |
| `estado` | varchar(20) | No | CHECK; DEFAULT 'BORRADOR' | Estado del ciclo de vida del registro. Valores: RETIRADA, VALIDADA, BORRADOR |
| `vigente_desde` | datetime2 | Sí |  | Fecha desde la que la versión está vigente |
| `vigente_hasta` | datetime2 | Sí |  | Vigente hasta |
| `aprobado_por` | uniqueidentifier | Sí | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `aprobado_en` | datetime2 | Sí |  | Fecha y hora UTC: aprobado |
| `creado_en` | datetime2 | No |  | Fecha y hora UTC de creación del registro |

Restricciones CHECK:

- `CK_reglas_estado`: `([estado]='RETIRADA' OR [estado]='VALIDADA' OR [estado]='BORRADOR')`
- `CK_reglas_expresion`: `([expresion_logica]='CUALQUIERA' OR [expresion_logica]='TODOS')`
- `CK_reglas_tipo`: `([tipo]='ALERTA' OR [tipo]='HIPOTESIS' OR [tipo]='HALLAZGO')`
- `CK_reglas_version`: `([version]>=(1))`
- `CK_reglas_vigencia`: `([vigente_hasta] IS NULL OR [vigente_desde] IS NULL OR [vigente_hasta]>[vigente_desde])`

### `conocimiento_reglas_criterios`

Criterios evaluables de cada regla.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `regla_id` | uniqueidentifier | No | FK → conocimiento_reglas.id; UNIQUE (regla_id, orden_criterio) | Referencia a conocimiento_reglas (reglas clínicas versionadas (anemia) |
| `analito_id` | uniqueidentifier | No | FK → conocimiento_analitos.id | Referencia a conocimiento_analitos (analitos con código loinc) |
| `operador` | varchar(20) | No | CHECK | Operador. Valores: DENTRO_REFERENCIA, FUERA_REFERENCIA, GT, GE, EQ, LE, LT |
| `umbral_numerico` | decimal(18,6) | Sí |  | Umbral numerico |
| `valor_codificado` | nvarchar(100) | Sí |  | Valor codificado |
| `unidad` | varchar(40) | Sí |  | Unidad de medida (UCUM) |
| `contexto` | varchar(100) | Sí |  | Contexto |
| `orden_criterio` | int | No | UNIQUE (regla_id, orden_criterio); CHECK | Orden criterio |

Restricciones CHECK:

- `CK_criterios_operador`: `([operador]='DENTRO_REFERENCIA' OR [operador]='FUERA_REFERENCIA' OR [operador]='GT' OR [operador]='GE' OR [operador]='EQ' OR [operador]='LE' OR [operador]='LT')`
- `CK_criterios_orden`: `([orden_criterio]>=(1))`

### `conocimiento_reglas_fuentes`

Fuentes que respaldan cada regla.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `regla_id` | uniqueidentifier | No | PK; FK → conocimiento_reglas.id | Referencia a conocimiento_reglas (reglas clínicas versionadas (anemia) |
| `fuente_id` | uniqueidentifier | No | PK; FK → conocimiento_fuentes.id | Referencia a conocimiento_fuentes (fuentes bibliográficas o institucionales del conocimiento clínico (oms) |

### `conocimiento_contenidos`

Contenido educativo y descriptivo asociado al conocimiento.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `analito_id` | uniqueidentifier | No | FK → conocimiento_analitos.id | Referencia a conocimiento_analitos (analitos con código loinc) |
| `fuente_id` | uniqueidentifier | No | FK → conocimiento_fuentes.id | Referencia a conocimiento_fuentes (fuentes bibliográficas o institucionales del conocimiento clínico (oms) |
| `idioma` | varchar(10) | No | DEFAULT 'es' | Idioma |
| `tipo` | varchar(40) | No | CHECK | Tipo o clasificación del registro. Valores: EDUCACION, LIMITACIONES, FACTORES, DESCRIPCION |
| `texto` | nvarchar(max) | Sí |  | Texto |
| `url_referencia` | nvarchar(1000) | Sí |  | Url referencia |
| `version` | int | No | DEFAULT 1 | Número de versión |
| `estado` | varchar(20) | No | CHECK; DEFAULT 'BORRADOR' | Estado del ciclo de vida del registro. Valores: RETIRADA, VALIDADA, BORRADOR |
| `revisado_por` | uniqueidentifier | Sí | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `revisado_en` | datetime2 | Sí |  | Fecha y hora UTC de la revisión |

Restricciones CHECK:

- `CK_contenidos_estado`: `([estado]='RETIRADA' OR [estado]='VALIDADA' OR [estado]='BORRADOR')`
- `CK_contenidos_tipo`: `([tipo]='EDUCACION' OR [tipo]='LIMITACIONES' OR [tipo]='FACTORES' OR [tipo]='DESCRIPCION')`

### `propuestas_clinicas`

Propuesta de hallazgos generada al evaluar una orden.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `orden_id` | uniqueidentifier | No | FK → ordenes_laboratorio.id; único UX_propuestas_orden | Referencia a ordenes_laboratorio (orden de laboratorio emitida por un médico o solicitada por el paciente) |
| `version_motor` | varchar(60) | No |  | Version motor |
| `estado` | varchar(25) | No | CHECK; DEFAULT 'PENDIENTE' | Estado del ciclo de vida del registro. Valores: SIN_EVIDENCIA, RECHAZADA, CORREGIDA, ACEPTADA, PENDIENTE |
| `resumen_propuesto` | nvarchar(max) | Sí |  | Resumen propuesto |
| `creado_en` | datetime2 | No |  | Fecha y hora UTC de creación del registro |
| `revisado_por` | uniqueidentifier | Sí | FK → medicos.id | Referencia a medicos (perfil profesional del médico vinculado a su usuario (registro profesional)) |
| `revisado_en` | datetime2 | Sí |  | Fecha y hora UTC de la revisión |
| `conclusion_medica` | nvarchar(max) | Sí |  | Conclusion medica |
| `version_fila` | rowversion | No |  | Versión de fila (rowversion) que el motor incrementa en cada cambio; sirve para la concurrencia optimista y para la sincronización por watermark |

Restricciones CHECK:

- `CK_propuestas_estado`: `([estado]='SIN_EVIDENCIA' OR [estado]='RECHAZADA' OR [estado]='CORREGIDA' OR [estado]='ACEPTADA' OR [estado]='PENDIENTE')`

Índices únicos:

- `UX_propuestas_orden` (orden_id)

### `propuestas_hallazgos`

Cada hallazgo propuesto con su tipo y estado de revisión.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `propuesta_id` | uniqueidentifier | No | FK → propuestas_clinicas.id; UNIQUE (propuesta_id, regla_id) | Referencia a propuestas_clinicas (propuesta de hallazgos generada al evaluar una orden) |
| `regla_id` | uniqueidentifier | No | FK → conocimiento_reglas.id; UNIQUE (propuesta_id, regla_id) | Referencia a conocimiento_reglas (reglas clínicas versionadas (anemia) |
| `regla_version` | int | No | FK → conocimiento_reglas.version | Referencia a conocimiento_reglas (reglas clínicas versionadas (anemia) |
| `tipo` | varchar(30) | No | CHECK | Tipo o clasificación del registro. Valores: ALERTA, HIPOTESIS, HALLAZGO |
| `explicacion` | nvarchar(max) | Sí |  | Explicacion |
| `estado_revision` | varchar(25) | No | CHECK; DEFAULT 'PENDIENTE' | Estado revision. Valores: RECHAZADA, CORREGIDA, ACEPTADA, PENDIENTE |
| `observacion_medica` | nvarchar(max) | Sí |  | Observacion medica |

Restricciones CHECK:

- `CK_hallazgos_estado`: `([estado_revision]='RECHAZADA' OR [estado_revision]='CORREGIDA' OR [estado_revision]='ACEPTADA' OR [estado_revision]='PENDIENTE')`
- `CK_hallazgos_tipo`: `([tipo]='ALERTA' OR [tipo]='HIPOTESIS' OR [tipo]='HALLAZGO')`

### `propuestas_hallazgos_evidencias`

Resultados que sustentan cada hallazgo propuesto.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `hallazgo_id` | uniqueidentifier | No | PK; FK → propuestas_hallazgos.id | Referencia a propuestas_hallazgos (cada hallazgo propuesto con su tipo y estado de revisión) |
| `resultado_id` | uniqueidentifier | No | PK; FK → resultados_laboratorio.id | Referencia a resultados_laboratorio (valor medido de un analito) |
| `valor_observado` | decimal(18,6) | Sí |  | Valor observado |
| `unidad_observada` | varchar(40) | Sí |  | Unidad observada |

### `propuestas_revisiones`

Decisión del médico sobre la propuesta: aceptar, corregir o rechazar.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `propuesta_id` | uniqueidentifier | No | FK → propuestas_clinicas.id | Referencia a propuestas_clinicas (propuesta de hallazgos generada al evaluar una orden) |
| `medico_id` | uniqueidentifier | No | FK → medicos.id | Referencia a medicos (perfil profesional del médico vinculado a su usuario (registro profesional)) |
| `decision` | varchar(25) | No | CHECK | Decision. Valores: RECHAZAR, CORREGIR, ACEPTAR |
| `motivo` | nvarchar(2000) | Sí |  | Motivo indicado por el usuario |
| `conclusion_corregida` | nvarchar(max) | Sí |  | Conclusion corregida |
| `revisada_en` | datetime2 | No |  | Fecha y hora UTC: revisada |

Restricciones CHECK:

- `CK_revisiones_decision`: `([decision]='RECHAZAR' OR [decision]='CORREGIR' OR [decision]='ACEPTAR')`

### `hallazgos_sombra_snapshots`

Instantánea inmutable del conocimiento usado en una evaluación en modo sombra.

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `orden_id` | uniqueidentifier | No | FK → ordenes_laboratorio.id | Referencia a ordenes_laboratorio (orden de laboratorio emitida por un médico o solicitada por el paciente) |
| `version_regla` | varchar(60) | No |  | Version regla |
| `modo` | varchar(10) | No | CHECK; DEFAULT 'SOMBRA' | Modo. Valores: SOMBRA |
| `modifica_decision` | bit | No | CHECK; DEFAULT 0 | Modifica decision |
| `creado_por` | uniqueidentifier | No | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `creado_en` | datetime2 | No |  | Fecha y hora UTC de creación del registro |

Restricciones CHECK:

- `CK_snapshots_modo`: `([modo]='SOMBRA')`
- `CK_snapshots_no_modifica`: `([modifica_decision]=(0))`

Triggers: `TR_snapshots_inmutables` (inmutabilidad)

### `hallazgos_sombra_items`

Hallazgos calculados en modo sombra (inmutables).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `snapshot_id` | uniqueidentifier | No | FK → hallazgos_sombra_snapshots.id; UNIQUE (snapshot_id, hallazgo) | Referencia a hallazgos_sombra_snapshots (instantánea inmutable del conocimiento usado en una evaluación en modo sombra) |
| `hallazgo` | varchar(20) | No | UNIQUE (snapshot_id, hallazgo); CHECK | Hallazgo. Valores: DIABETES, HIERRO, ANEMIA |
| `categoria` | varchar(60) | No |  | Categoria |
| `corte_valor` | decimal(18,6) | Sí |  | Corte valor |
| `corte_unidad` | varchar(20) | Sí |  | Corte unidad |
| `fuente` | varchar(120) | No |  | Fuente |
| `motivo` | nvarchar(500) | Sí |  | Motivo indicado por el usuario |

Restricciones CHECK:

- `CK_items_hallazgo`: `([hallazgo]='DIABETES' OR [hallazgo]='HIERRO' OR [hallazgo]='ANEMIA')`

Triggers: `TR_items_inmutables` (inmutabilidad)

### `hallazgos_sombra_evidencias`

Evidencias de los hallazgos en modo sombra (inmutables).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `item_id` | uniqueidentifier | No | PK; FK → hallazgos_sombra_items.id | Referencia a hallazgos_sombra_items (hallazgos calculados en modo sombra (inmutables)) |
| `resultado_id` | uniqueidentifier | No | PK; FK → resultados_laboratorio.id | Referencia a resultados_laboratorio (valor medido de un analito) |
| `rol` | varchar(40) | No |  | Rol |
| `valor_observado` | decimal(18,6) | No |  | Valor observado |
| `unidad_observada` | varchar(40) | No |  | Unidad observada |

Triggers: `TR_evidencias_inmutables` (inmutabilidad)

### `hallazgos_sombra_ediciones`

Ediciones del médico sobre los hallazgos en modo sombra (inmutables).

| Columna | Tipo | Nulo | Clave / restricción | Descripción |
|---|---|---|---|---|
| `id` | uniqueidentifier | No | PK | Identificador único (UUID) del registro |
| `snapshot_id` | uniqueidentifier | No | FK → hallazgos_sombra_snapshots.id | Referencia a hallazgos_sombra_snapshots (instantánea inmutable del conocimiento usado en una evaluación en modo sombra) |
| `hallazgo` | varchar(20) | No | CHECK | Hallazgo. Valores: DIABETES, HIERRO, ANEMIA |
| `accion` | varchar(20) | No | CHECK | Acción realizada. Valores: MODIFICAR, DESCARTAR, CONFIRMAR |
| `categoria_anterior` | varchar(60) | No |  | Categoria anterior |
| `categoria_nueva` | varchar(60) | No |  | Categoria nueva |
| `motivo` | nvarchar(500) | No |  | Motivo indicado por el usuario |
| `medico_user_id` | uniqueidentifier | No | FK → usuarios.id | Referencia a usuarios (cuenta de acceso de cada persona (paciente o personal)) |
| `creado_en` | datetime2 | No |  | Fecha y hora UTC de creación del registro |

Restricciones CHECK:

- `CK_ediciones_accion`: `([accion]='MODIFICAR' OR [accion]='DESCARTAR' OR [accion]='CONFIRMAR')`
- `CK_ediciones_hallazgo`: `([hallazgo]='DIABETES' OR [hallazgo]='HIERRO' OR [hallazgo]='ANEMIA')`

Triggers: `TR_ediciones_inmutables` (inmutabilidad)
