# ADA Transport Layer (Fase 12.3)

## Descripción General

La **Capa de Transporte** (`ada.transport`) es un adaptador externo desacoplado del ADA Core que expone el runtime de servicio (`ADAServiceRuntime`) a clientes de red, APIs REST HTTP, WebSockets, CLI y extensiones IDE.

Transport es un **adaptador de interfaz**, NO una capa de negocio. No duplica ni altera la orquestación del proyecto, las políticas de seguridad ni la ejecución confinado en el sistema operativo.

---

## Arquitectura

```text
                    CLIENTES EXTERNOS
       ┌──────────────┬──────────────┬──────────────┐
       │              │              │              │
      CLI          HTTP API      WebSocket        IDE
       │              │              │              │
       └──────────────┴──────────────┴──────────────┘
                              │
                              ▼
                     HTTPTransportAdapter
                              │
                              ▼
                     ADAServiceRuntime
                              │
                              ▼
                         ADAService
                              │
                              ▼
                         ADA CORE
```

---

## Módulos de la Capa de Transporte

- **`ada.transport.base`**:
  - `TransportRequest`: Objeto contenedor de solicitud de transporte.
  - `TransportResponse`: Objeto contenedor de respuesta de transporte (código HTTP, headers, body JSON).
  - `TransportAdapter`: Adaptador abstracto independiente del framework que convierte solicitudes en operaciones de `ADAServiceRuntime`.
- **`ada.transport.serialization`**:
  - Serializador JSON determinista para entidades del Service Layer (`ServiceRequest`, `ServiceResponse`, `ServiceEvent`, `ServiceError`).
  - Deserializador seguro con validación de límites (máx 1MB body JSON, máx 64KB objective).
- **`ada.transport.errors`**:
  - `TransportError`: Modelo de error estandarizado (`INVALID_REQUEST`, `MALFORMED_JSON`, `REQUEST_NOT_FOUND`, `PAYLOAD_TOO_LARGE`, `INTERNAL_TRANSPORT_ERROR`).
  - Evita la exposición de tracebacks internos o credenciales del sistema.
- **`ada.transport.http`**:
  - `HTTPTransportAdapter`: Adaptador RESTful HTTP que mapea verbos y rutas a `ADAServiceRuntime`.
  - `create_fastapi_app(runtime)`: Generador opcional de aplicación FastAPI para servidores ASGI.
- **`ada.transport.client`**:
  - `HTTPTransportClient`: Cliente HTTP en Python puro (usando `urllib.request`) para interactuar con la API de transporte de ADA.

---

## API RESTful HTTP

### Endpoints Disponibles

| Verbo | Ruta | Código HTTP Exitoso | Descripción |
| :--- | :--- | :--- | :--- |
| `POST` | `/requests` | `202 Accepted` | Envía una `ServiceRequest`. Retorna el `request_id`. |
| `GET` | `/requests/{id}` | `200 OK` | Consulta el `ServiceStatus` y el flag `cancellation_requested`. |
| `GET` | `/requests/{id}/events` | `200 OK` | Recupera los `ServiceEvent` (soporta `after_sequence=N`). |
| `GET` | `/requests/{id}/result` | `200 OK` | Recupera la respuesta final `ServiceResponse` (o `null` si está en ejecución). |
| `POST` | `/requests/{id}/cancel` | `200 OK` | Registra la intención de cancelación (`cancellation_requested=True`). |

---

## Ejemplo de Uso HTTP

### POST /requests
**Request Payload**:
```json
{
  "objective": "Build backend REST API",
  "workspace": "C:\AI-Agent\workspace\demo",
  "request_id": "req-demo-100"
}
```
**Response (202 Accepted)**:
```json
{
  "request_id": "req-demo-100",
  "status": "ACCEPTED",
  "href": "/requests/req-demo-100",
  "message": "Request accepted for asynchronous processing."
}
```

### POST /requests/req-demo-100/cancel
**Response (200 OK)**:
```json
{
  "request_id": "req-demo-100",
  "cancelled": true,
  "status": "RUNNING",
  "cancellation_requested": true,
  "note": "Cancellation intent registered. Status remains active until worker completes."
}
```

---

## Límites y Seguridad

1. **Sin Bypasses Directos**:
   - `ada.transport` NO contiene llamadas a `subprocess`, `os.system`, `CreateProcess`, `CommandSpec`, `GitTool` ni `SandboxManager`.
   - Toda interacción pasa estrictamente por `ADAServiceRuntime`.
2. **Límites Sanitizados de Entrada**:
   - Body máximo de solicitud JSON: 1 MB.
   - Longitud máxima del campo `objective`: 64 KB.
3. **Manejo Sanitizado de Errores**:
   - Los tracebacks internos y variables de entorno no son expuestos al cliente HTTP.


---

## Streaming de Eventos en Tiempo Real (Fase 12.4)

### `GET /requests/{request_id}/events/stream`
Endpoint SSE (Server-Sent Events) que transmite los `ServiceEvent` a medida que ocurren.
Soporta `after_sequence=N` para reconexiones sin pérdida de datos.
Consulta `docs/event-streaming.md` para detalles completos.
