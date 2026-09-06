# ADA Active Process Cancellation Pipeline

## 1. Overview & Architectural Principles

Phase 12.6 introduces full end-to-end active process cancellation for ADA.

When a cancellation request is issued, ADA cooperatively propagates a `CancellationSignal` down through the architecture directly to the executing `Win32JobManager`. The Job Object immediately invokes `kernel32.TerminateJobObject()`, terminating the active process and all descendant child processes in Windows.

```text
                                CLIENT
                                   │
                                   ▼
                         POST /requests/{id}/cancel
                                   │
                                   ▼
                         HTTPTransportAdapter
                                   │
                                   ▼
                         ADAServiceRuntime.cancel()
                                   │
                                   ▼
                          CancellationSignal
                                   │
                                   ▼
                          ProjectOrchestrator
                                   │
                                   ▼
                             TaskExecutor
                                   │
                                   ▼
                            SandboxManager
                                   │
                                   ▼
                            Win32JobManager
                                   │
                                   ▼
                         TerminateJobObject()
                            ┌──────┴──────┐
                            ▼             ▼
                         PROCESS     DESCENDANTS
                            │             │
                            └──────┬──────┘
                                   ▼
                              HANDLE CLEANUP
                                   │
                                   ▼
                           ServiceStatus.CANCELLED
                                   │
                                   ▼
                          ServiceEventStore (SSE)
```

---

## 2. Single Process Termination Mechanism

In strict compliance with ADA architecture:
- **NO `os.kill()`, `os.killpg()`, `TerminateProcess()`, or `taskkill`** are used.
- `Win32JobManager` remains the SINGLE source of truth for process termination via `TerminateJobObject()`.

---

## 3. Cancellation Signal & State Semantics

- **`CancellationSignal`**: Pure Python, thread-safe, transport-agnostic signal.
- **Active State Handling**:
  - `Runtime.cancel()` sets `cancellation_requested = True` and emits `REQUEST_CANCEL_REQUESTED`.
  - While active processes are terminating, status remains in active state (`RUNNING`).
  - Status transitions to `CANCELLED` ONLY AFTER active processes and descendants are confirmed terminated by `Win32JobManager` and Core execution.
- **Race Condition Resolution**:
  - **Cancellation vs Timeout**: If cancellation is triggered, `cancelled` takes precedence over timeout.
  - **Cancellation vs Task Completion**: If process exits naturally before cancellation signal fires, result is recorded cleanly without error or double termination.
  - **Idempotency**: Repeated `cancel()` calls on the same request return safely without duplicate cleanup or double handle release.
