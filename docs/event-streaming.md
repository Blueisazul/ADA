# ADA Event Streaming Layer (Fase 12.4)

## Descripción General

La **Capa de Streaming de Eventos** (`ada.transport.stream`) proporciona observabilidad en tiempo real sobre la ejecución de solicitudes en ADA.

Utiliza exclusivamente `ServiceEventStore` (`ada.service.event_store`) como **Única Fuente de Verdad** (Single Source of Truth), adaptando los eventos a transmisiones en vivo vía Server-Sent Events (SSE) y polling incremental.

---

## Arquitectura de Observabilidad

```text
                 ADA CORE
                    │
                    ▼
              ADAService
                    │
                    ▼
           ADAServiceRuntime
                    │
                    ▼
          ServiceEventStore (Single Source of Truth)
                    │
          ┌─────────┴──────────┐
          │                    │
          ▼                    ▼
      HTTP Polling       EventStreamGenerator (SSE)
                               │
                        GET /requests/{id}/events/stream?after_sequence=N
                               │
                               ▼
                            CLIENTE
```

---

## Semántica de Eventos

### 1. Secuencia Monotónica e Incrementalidad
Cada `ServiceEvent` emitido por el sistema contiene una secuencia estrictamente monotónica (1, 2, 3... N) por `request_id`.

### 2. Semántica de Reanudación (`after_sequence=N`)
El cliente puede especificar el parámetro de consulta `after_sequence=N`. El generador de streaming entregará **únicamente** aquellos eventos con `sequence > N` (ej. N+1, N+2...), permitiendo reconexiones sin duplicación ni pérdida de eventos.

### 3. Backpressure y Clientes Lentos
- Los eventos son almacenados en `ServiceEventStore` en memoria.
- `EventStreamGenerator` lee eventos a demanda a medida que el cliente los consume.
- Un cliente lento o pausado **NO** bloquea el hilo worker de ADA, ni el orquestador, ni otras solicitudes concurrentes.

### 4. Desconexión del Cliente
- La desconexión o interrupción del cliente limpia la conexión de transporte sin cancelar la ejecución de ADA.
- Para cancelar una solicitud, el cliente debe invocar explícitamente `POST /requests/{id}/cancel`.

### 5. Eventos Terminales
- Eventos de tipo `PROJECT_COMPLETED`, `REQUEST_FAILED` o `REQUEST_CANCELLED` marcan la culminación del stream. Una vez entregados todos los eventos pendientes, el generador cierra limpiamente la conexión.

---

## Endpoint SSE (Server-Sent Events)

### `GET /requests/{request_id}/events/stream`

**Parámetros de consulta**:
- `after_sequence` (opcional, entero): Secuencia a partir de la cual recibir eventos (`sequence > after_sequence`).

**Formato SSE del Marco**:
```text
event: service_event
id: 1
data: {"event_id": "...", "request_id": "req-1", "sequence": 1, "event_type": "REQUEST_ACCEPTED", "timestamp": "...", "payload": {}}

event: service_event
id: 2
data: {"event_id": "...", "request_id": "req-1", "sequence": 2, "event_type": "PLAN_CREATED", "timestamp": "...", "payload": {}}

```

---

## Uso con HTTPTransportClient

```python
from ada.transport import HTTPTransportClient

client = HTTPTransportClient("http://127.0.0.1:8000")
res = client.submit(objective="Build backend service", workspace="C:\\workspace")
req_id = res["request_id"]

# Consumir eventos en tiempo real
for event in client.stream_events(req_id):
    print(f"[{event.sequence}] {event.event_type}: {event.payload}")
```
