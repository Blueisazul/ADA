# ADA — Architecture & Local Persistence Specification (Phase 12.8)

## 1. Persistencia en ADA
Persistencia en ADA significa el almacenamiento durable y local del estado relevante de los proyectos y solicitudes ejecutadas. Permite que ADA conserve y recupere el estado completo (`Project`, `ProjectComponent`, `Task`, `Plan`, `ServiceRequest`, `ServiceResponse`, `ServiceEvent`) tras reinicios del proceso o fallos del entorno, sin alterar la arquitectura de capas existente.

## 2. Lo que SE persiste
- **Proyectos (`projects`)**: `project_id`, `name`, `workspace`, `description`, `status`, `created_at`, `metadata`.
- **Componentes (`components`)**: `component_id`, `project_id`, `name`, `component_type`, `path`, `description`, `metadata`.
- **Tareas (`tasks`)**: `task_id`, `project_id`, `title`, `description`, `status`, `priority`, `dependencies`, `component_id`, `created_at`, `updated_at`, `metadata`.
- **Planes (`plans`)**: `plan_id`, `project_id`, `objective`, `status`, `task_ids`, `created_at`, `updated_at`, `metadata`.
- **Solicitudes de Servicio (`service_requests`)**: `request_id`, `owner_principal_id`, `project_id`, `objective`, `workspace`, `status`, `cancellation_requested`, `created_at`, `updated_at`, `metadata`.
- **Respuestas de Servicio (`service_responses`)**: `request_id`, `project_id`, `status`, `success`, `summary`, `error`, `result_json`, `finished_at`, `duration_ms`.
- **Eventos de Servicio (`service_events`)**: `request_id`, `sequence`, `event_type`, `timestamp`, `project_id`, `task_id`, `payload`.

## 3. Lo que NO se persiste
- Estado de ejecución en memoria: `ThreadPoolExecutor`, `Future`, `CancellationSignal`, locks, callbacks, procesos activos (`subprocess.Popen`), Windows handles, Job Objects, pipes y threads.

## 4. Backend Elegido y Justificación
Se eligió **`sqlite3`** de la biblioteca estándar de Python:
- **Cero dependencias externas**: Cumple estrictamente con la restricción de no instalar librerías adicionales.
- **Modo WAL (Write-Ahead Logging)**: Permite lecturas concurrentes sin bloquear escrituras y ofrece recuperabilidad probada ante interrupciones repentinas o crashes del sistema operativo.
- **Garantías ACID y Transaccionales**: Asegura escrituras atómicas por lote o entidad.
- **Compatibilidad total con Windows**: Comportamiento atómico robusto sin problemas de sustitución o bloqueo de archivos abiertos.

## 5. Schema Versioning
- `SCHEMA_VERSION = 1` almacenado mediante `PRAGMA user_version`.
- Al abrir la base de datos, ADA valida la versión. Si `user_version > SCHEMA_VERSION`, se produce una excepción estructurada `IncompatibleSchemaError` impidiendo la lectura/corrupción silenciosa de esquemas desconocidos.

## 6. Atomicidad y Crash Safety
- Todas las operaciones de inserción y actualización se ejecutan dentro de transacciones SQLite implícitas/explícitas (`conn.commit()`).
- El modo WAL previene escrituras incompletas y truncamientos de archivos.

## 7. Manejo de Corrupción e Incompatibilidad
- Ante datos inválidos o corrupción del archivo SQLite, ADA lanza errores estructurados (`PersistenceCorruptionError`, `PersistenceError`).
- Nunca inventa estado, no marca tareas incompletas como `COMPLETED` ni ignora fallos de consistencia.

## 8. Concurrencia
- Acceso multi-thread protegido mediante `threading.RLock()` dentro de la capa `SQLitePersistenceStore`.
- Concurrencia a nivel de base de datos delegada a SQLite en modo WAL con `timeout=10.0` s para evitar bloqueos por contención.

## 9. Ownership y Frontera de Seguridad
- El principal autenticado (`owner_principal_id`) se persiste junto con cada `ServiceRequest`.
- La capa de Transporte y Autorización (`AuthorizationPolicy`) valida el propietario del recurso (`resource_owner_id`) impidiendo la recuperación no autorizada entre diferentes principados.

## 10. Seguridad y Sanitización de Secretos
- Los metadatos y cargas útiles (`payload`, `result`, `metadata`) se filtran mediante `sanitize_dict()` antes de ser guardados en disco.
- Claves sensibles como `password`, `secret`, `token`, `authorization`, `cookie`, `api_key` se reemplazan por `"[REDACTED]"`.
- handles, threads y llamadas de sistema nunca son serializados.

## 11. Restart & Recovery (Paso 6)
- Durante la inicialización (`ADAServiceRuntime`), se invoca `recover_interrupted_requests()`.
- Solicitudes no terminales (`RUNNING`, `PLANNING`, `ACCEPTED`, `VERIFICATION_STARTED`) dejadas inconclusas al momento del apagado o crash se recuperan como `CANCELLED` con la marca `recovered_after_restart: True` en sus metadatos.
- Se evita la conversión errónea o engañosa de trabajos interrumpidos en exitosos.

## 12. Relación Arquitectónica
- **`ServiceRequestRegistry`**: Delega la durabilidad de estado de solicitudes a `PersistenceStore`, manteniendo su rol como registro centralizado.
- **`ServiceEventStore`**: Utiliza `PersistenceStore` como respaldo durable para eventos y recarga eventos desde SQLite cuando no se encuentran en la memoria.
- **`AuditLogger`**: Mantiene la trazabilidad y auditoría de gobernanza de seguridad de forma independiente sin duplicación.
- **`PersistenceStore`**: Proporciona soporte de persistencia durable detrás del runtime sin convertirse en scheduler ni ejecutar procesos.

## 13. Preparación Futura (Fases Posteriores)
- El almacenamiento estructurado de proyectos, componentes, planes, tareas e historial de eventos deja la base preparada para la implementación futura de comandos como `ada resume` o trazabilidad histórica de proyectos.

## 14. Lo que NO se implementó aún
- Ejecución resume automática.
- Sincronización multi-nodo o persistencia remota (PostgreSQL / Redis).
- Interfaz gráfica web de administración.
