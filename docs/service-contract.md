# ADA Service Contract (v0.1)

## Propósito

El **ADA Service Contract** establece la interfaz formal de aplicación que desacopla la arquitectura interna de ADA Core (`Project`, `Planner`, `ProjectOrchestrator`, `TaskExecutor`, `VerificationEngine`, `SandboxManager`) de las interfaces de cliente (CLI, WebSocket, SSE, API HTTP, extensiones IDE para VS Code / JetBrains).

---

## Arquitectura de Capas

```text
Client (Terminal / CLI / IDE / WebSocket / HTTP)
       ↓
ADA Service Contract (ServiceRequest, ServiceResponse, ServiceEvent, ServiceError)
       ↓
ADAService Application Coordinator
       ↓
ADA Core (Project, Planner, Plan, Task)
       ↓
ProjectOrchestrator
       ↓
TaskExecutor
       ↓
Policy / Approval / Audit
       ↓
SandboxManager (AppContainer + Job Object)
       ↓
Proceso Confinado
```

---

## Modelos Principales

### 1. ServiceRequest
Solicitud inmutable y serializable enviada por el cliente.

- `request_id`: Identificador único de la solicitud (auto-generado o cliente).
- `objective`: Descripción del objetivo de alto nivel (requerido).
- `workspace`: Ruta absoluta normalizada del espacio de trabajo (requerido).
- `project_id`: ID de proyecto opcional.
- `metadata`: Diccionario de metadatos contextuales.
- `options`: Opciones de orquestación (`max_concurrency`, `fail_fast`, `auto_verify`).

### 2. ServiceResponse
Resultado estructurado retornado al cliente tras completar o fallar la solicitud.

- `request_id`: ID de la solicitud correspondiente.
- `project_id`: ID del proyecto aggregate root asociado.
- `status`: Estado del servicio (`ServiceStatus`).
- `success`: Booleano determinista.
- `summary`: Resumen en lenguaje natural del resultado.
- `task_results`: Diccionario de resultados de ejecución por tarea.
- `verification_results`: Diccionario de resultados de verificación por tarea.
- `errors`: Lista de errores estructurados (`ServiceError`).

### 3. ServiceStatus
Ciclo de vida independiente de la solicitud del cliente:

`ACCEPTED` → `PLANNING` → `RUNNING` → `VERIFYING` → `COMPLETED` / `FAILED` / `CANCELLED` / `BLOCKED`

### 4. ServiceEvent & EventSink
Sistema de transporte agnóstico para eventos de progreso en tiempo real.

Cada evento contiene:
- `event_id`: ID único del evento.
- `request_id`: ID de la solicitud.
- `sequence`: Entero estrictamente creciente por solicitud (1, 2, 3...).
- `event_type`: Tipo de evento (`REQUEST_ACCEPTED`, `PLANNING_STARTED`, `PLAN_CREATED`, `TASK_STARTED`, `TASK_COMPLETED`, `TASK_FAILED`, `VERIFICATION_STARTED`, `VERIFICATION_PASSED`, `VERIFICATION_FAILED`, `PROJECT_COMPLETED`, `REQUEST_FAILED`, `REQUEST_CANCELLED`).
- `timestamp`: Timestamp ISO 8601 UTC.
- `payload`: Metadatos específicos del evento.

### 5. ServiceError
Manejo estructurado de errores con categorización:

Categorías:
- `VALIDATION`
- `POLICY`
- `APPROVAL`
- `EXECUTION`
- `VERIFICATION`
- `SANDBOX`
- `TIMEOUT`
- `CANCELLATION`
- `INTERNAL`

Los tracebacks internos permanecen en la capa de `AuditLogger` y no son expuestos al cliente público.

---

## Garantías de Seguridad

1. **Sin Subprocess Directo**: `ADAService` no invoca `subprocess`, `shell=True`, `os.system`, `eval` ni `exec`. Delegación estricta a `ADA Core`.
2. **Confinamiento de Workspace**: Validación estricta de rutas absolutas.
3. **No-Bypass**: Todo comando ejecutado pasa obligatoriamente por `ExecutionPolicy`, `ApprovalSystem`, `AuditLogger` y `SandboxManager` (AppContainer + Job Object).

---

## Evolución Futura & Compatibilidad

- Versionado explícito: `CONTRACT_VERSION = "0.1"`.
- Futuros adaptadores de transporte (CLI, WebSocket, SSE, HTTP API, IDE Plugin) consumirán directamente `ADAService.handle()` y suscribirán sus renderizadores/sockets al `EventSink`.
