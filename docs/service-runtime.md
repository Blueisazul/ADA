# ADA Service Runtime (Fase 12.2 / 12.2.1)

## Descripción General

El **ADA Service Runtime** (`ADAServiceRuntime`) administra el ciclo de vida de las solicitudes (`ServiceRequest`) dirigidas a ADA Core sin exponer ni acoplar ningún transporte externo (HTTP, WebSocket, SSE, CLI, etc.).

Proporciona una interfaz unificada y segura en memoria para:
- Enviar solicitudes de ejecución (`submit`).
- Consultar el estado del ciclo de vida (`get_status`).
- Verificar la intención de cancelación (`is_cancellation_requested`).
- Consultar eventos emitidos incrementalmente (`get_events`).
- Obtener la respuesta final (`get_result`).
- Solicitar la cancelación de una ejecución (`cancel`).

---

## Arquitectura

```text
Client (CLI / HTTP / WS / IDE)
        │
        ▼
   ADAServiceRuntime
  ┌─────┴──────────────────┐
  ▼                        ▼
ServiceRequestRegistry   ServiceEventStore ◄── RuntimeEventSink
  │                        │                            ▲
  └───────────┬────────────┘                            │
              ▼                                         │
          ADAService ───────────────────────────────────┘
              │
              ▼
           ADA Core
 (Planner → Orchestrator → TaskExecutor → VerificationEngine)
```

---

## Flujo del Ciclo de Vida de una Solicitud (Lifecycle & Integridad de Cancelación)

```text
submit(request)
       │
       ▼
   ACCEPTED ────── cancel() ──────► CANCELLED (Inmediato antes de worker)
       │
       ▼
   PLANNING / RUNNING / VERIFYING ── cancel() ──► status: RUNNING
       │                                           cancellation_requested: True
       │                                           event: REQUEST_CANCEL_REQUESTED
       │
       ▼
 Core Termina ───────────────────────────────────► status: CANCELLED
                                                   event: REQUEST_CANCELLED
```

### Distinción de Estados y Cancelación (Fase 12.2.1)

- **`cancellation_requested`**: Flag interno y metadata que indica la **intención** del cliente de cancelar la solicitud. No altera inmediatamente el estado a `CANCELLED` si la ejecución sigue activa.
- **`ServiceStatus.CANCELLED`**: Estado terminal que representa la **finalización real** de la solicitud como consecuencia de la cancelación.
- **`REQUEST_CANCEL_REQUESTED`**: Evento emitido al momento en que el usuario o cliente solicita cancelar una ejecución activa (`RUNNING`, `PLANNING`, `VERIFYING`).
- **`REQUEST_CANCELLED`**: Evento emitido únicamente al culminar la cancelación (inmediatamente si estaba en `ACCEPTED`, o al terminar el worker activo).

---

## Comportamiento de `cancel(request_id)`

1. **Solicitud Pendiente (`ACCEPTED`)**:
   - Transiciona inmediatamente el estado a `ServiceStatus.CANCELLED`.
   - Emite el evento `REQUEST_CANCELLED`.
   - Registra el `ServiceResponse` con estado `CANCELLED`.

2. **Solicitud Activa (`PLANNING`, `RUNNING`, `VERIFYING`)**:
   - Registra `cancellation_requested = True`.
   - Mantiene el estado activo (`RUNNING`) sin falsificar la finalización mientras el proceso del sistema operativo continúa operando.
   - Emite el evento `REQUEST_CANCEL_REQUESTED`.
   - Al terminar el worker en segundo plano, finaliza la respuesta con estado `CANCELLED` y emite el evento `REQUEST_CANCELLED`.

3. **Solicitud Terminal (`COMPLETED`, `FAILED`, `BLOCKED`, `CANCELLED`)**:
   - No modifica el estado o resultado histórico (ej. una solicitud `COMPLETED` permanece `COMPLETED`).
   - Retorna `{"cancelled": False, "reason": "Request is already terminal."}`.

---

## Registro de Solicitudes (`ServiceRequestRegistry`)

- Almacena en memoria las solicitudes activas y finalizadas.
- Garantiza la seguridad en accesos concurrentes mediante `threading.RLock`.
- Maneja carreras entre `cancel()` y la finalización del worker de forma determinista.

---

## Almacén de Eventos (`ServiceEventStore` & `RuntimeEventSink`)

- `RuntimeEventSink` implementa el contrato `EventSink`.
- `ServiceEventStore` almacena eventos por `request_id` con secuencia estrictamente incremental (1, 2, 3...).
- Permite la consulta incremental con `get_events(request_id, after_sequence=N)` para streaming en tiempo real.

---

## Idempotencia y Concurrencia

- `submit()` con un `request_id` duplicado no ejecuta ADA Core dos veces.
- Todas las estructuras de datos compartidas están resguardadas con candados reentrantes (`RLock`), evitando condiciones de carrera.

---

## Garantías de Seguridad y No-Bypass

- El runtime no invoca `subprocess`, `os.system`, `shell=True`, `CreateProcess`, `eval` ni `exec` directamente.
- No se introdujo `CancellationToken` violando las reglas del Core.
- El SandboxManager, Job Object, Policy, Approval y Audit permanecen intactos como únicos controladores de ejecución de procesos.
