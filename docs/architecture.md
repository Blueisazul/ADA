# ADA Architecture Specification

## 1. Overview & Architectural Principles

ADA (Autonomous Developer Agent) is an autonomous, deterministic execution agent built for software engineering automation on Windows platforms.

The system is strictly layered and enforces strong boundaries between client interfaces, service orchestration, core planning/execution, security governance, and process isolation.

```text
                    CLIENTS (CLI / HTTP / SSE / IDE)
                                   │
                                   ▼
                            TRANSPORT LAYER
                 (HTTPTransportAdapter, SSE Streaming)
                                   │
                                   ▼
                          SERVICE RUNTIME LAYER
               (ADAServiceRuntime, Registry, EventStore)
                                   │
                                   ▼
                           ADA SERVICE LAYER
                              (ADAService)
                                   │
                                   ▼
                            ADA CORE LAYER
              (Planner, Orchestrator, TaskExecutor, Verification)
                                   │
                                   ▼
                       SECURITY & GOVERNANCE LAYER
                     (PathPolicy, GitPolicy, AuditLogger)
                                   │
                                   ▼
                            EXECUTION LAYER
                 (CommandSpec, GitTool, SandboxManager)
                                   │
                                   ▼
                           ISOLATION LAYER
                     (AppContainer + Job Objects)
                                   │
                                   ▼
                           WINDOWS PROCESS
```

---

## 2. Layer Responsibilities & Single Sources of Truth

| Layer | Component | Single Source of Truth | Primary Responsibility |
|---|---|---|---|
| **Core** | `Project` | `ada.project.Project` | Project DAG state & dependency validation |
| **Core** | `Task` | `ada.task.Task` | Task state lifecycle & execution step definition |
| **Core** | `Planner` | `ada.planner.Planner` | Objective decomposition into executable Projects/Tasks |
| **Core** | `ProjectOrchestrator` | `ada.orchestrator.ProjectOrchestrator` | DAG topological traversal & execution control loop |
| **Core** | `TaskExecutor` | `ada.executor.TaskExecutor` | Step-by-step task execution within isolated Sandbox |
| **Core** | `VerificationEngine` | `ada.verification.VerificationEngine` | Multi-check verification (files, checks, commands) |
| **Service** | `ServiceRequestRegistry` | `ada.service.registry.ServiceRequestRegistry` | Asynchronous request state & status registry |
| **Service** | `ServiceEventStore` | `ada.service.event_store.ServiceEventStore` | Monotonic request event history & live event source |
| **Service** | `ADAServiceRuntime` | `ada.service.runtime.ADAServiceRuntime` | Async worker thread lifecycle, queueing & cancellation |
| **Transport** | `HTTPTransportAdapter` | `ada.transport.http.HTTPTransportAdapter` | Protocol translation (RESTful & SSE endpoints) |
| **Transport** | `EventStreamGenerator` | `ada.transport.stream.EventStreamGenerator` | Protocol-agnostic real-time event streaming & resumption |
| **Security** | `PathPolicy` | `ada.security.path_policy.PathPolicy` | Canonical workspace path resolution & confinement |
| **Security** | `GitPolicy` | `ada.security.git_policy.GitPolicy` | Git command safety & argument validation |
| **Security** | `AuditLogger` | `ada.tools.audit.AuditLogger` | Security audit trail & parameter secret redaction |
| **Execution** | `SandboxManager` | `ada.tools.execution.sandbox_manager.SandboxManager` | Process isolation & Windows AppContainer lifecycle |
| **Execution** | `Win32JobManager` | `ada.tools.execution.job.Win32JobManager` | Low-level Win32 Job Object resource limit enforcement |

---

## 3. Official Execution Path

All process execution within ADA MUST follow the official execution chain:

```text
USER REQUEST
   │
   ▼
HTTPTransportAdapter / Client
   │
   ▼
ADAServiceRuntime (Background Worker Thread)
   │
   ▼
ADAService.execute_request()
   │
   ▼
Planner.plan_project()
   │
   ▼
ProjectOrchestrator.execute_project()
   │
   ▼
TaskExecutor.execute_task()
   │
   ▼
CommandSpec / GitTool (with PathPolicy & GitPolicy validation)
   │
   ▼
SandboxManager.run_in_sandbox()
   │
   ▼
Win32JobManager.create_job() + AppContainer process creation
   │
   ▼
WINDOWS PROCESS
```

---

## 4. Legacy Isolation & Compatibility

To preserve compatibility while keeping ADA Core clean, legacy components are strictly isolated:

- `ada/application.py` & `ada/cli.py`: Legacy single-turn terminal application entry points.
- `ada/agent/`: Legacy LLM conversational loop (`AgentLoop`).
- `ada/sessions/` & `ada/memory/`: Legacy session persistence and retrieval.
- `ada/tools/execution/shell.py`: Compatibility wrapper delegating directly to `CommandSpec`.

---

## 5. Security & Boundary Guarantees

1. **No Direct Execution Bypasses**: Transport, Service, Planner, and Verification layers NEVER import or invoke `subprocess`, `Popen`, `os.system`, or `CreateProcess` directly. All execution is delegated through `TaskExecutor` -> `CommandSpec` -> `SandboxManager`.
2. **Workspace Confinement**: All file operations and path resolutions are verified against `PathPolicy` to prevent path traversal, symlink escapes, or directory escape outside the configured workspace.
3. **No Uncontrolled Process Termination**: Transport adapters strictly manage request cancellation state via `ADAServiceRuntime.cancel()`, which signals cooperative cancellation without invoking OS termination primitives (`TerminateProcess`, `TerminateJobObject`, `os.kill`).
