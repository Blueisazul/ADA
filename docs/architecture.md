# ADA 0.2.0 -- ARCHITECTURE DOCUMENTATION

## 1. PIPELINE OVERVIEW

ADA 0.2.0 processes software engineering requests through a multi-layered, strictly governed pipeline:

```text
[Client Layer]         HTTPTransportClient / CLI
                             │
[Transport Layer]      HTTPTransportAdapter (SSE Streamer / REST API)
                             │
[Service Layer]        ADAServiceRuntime ── ADAService
                             │
[Planner Layer]        PlannerEngine (DAG Decomposition)
                             │
[Orchestration Layer]  Orchestrator
                             │
[Execution Layer]      TaskExecutor
                             │
[Governance Layer]     CommandPolicy & PathPolicy
                             │
[Sandbox Layer]        AppContainerSandbox + Win32 Job Object
                             │
[Verification Layer]   VerificationEngine (Multi-Spec Gate)
                             │
[Persistence Layer]    SQLiteEventStore (Transaction Log)
```

---

## 2. COMPONENT DEEP DIVE

### 2.1 Transport Layer (`ada.transport`)
- **`HTTPTransportAdapter`**: Handles REST API requests (`/api/v1/requests`, `/status`, `/result`, `/cancel`) and Server-Sent Events (`/events`).
- **`HTTPTransportClient`**: Standard client implementation for interacting with ADA service programmatically.

### 2.2 Service Layer (`ada.service`)
- **`ADAServiceRuntime`**: High-level runtime managing request lifecycles, background execution threads, active cancellation signals, and event dispatching.
- **`ADAService`**: Core service contract interface defining request handling semantics.

### 2.3 Planner Layer (`ada.planner`)
- **`PlannerEngine`**: Takes a high-level `ServiceRequest` objective and generates a `Project`, `Plan`, and Directed Acyclic Graph (DAG) of executable `Task` objects.

### 2.4 Orchestration Layer (`ada.orchestrator`)
- **`Orchestrator`**: Manages DAG execution order, resolving dependencies, tracking task readiness, and triggering verification checks upon task completion.

### 2.5 Governance & Security Layer (`ada.security`)
- **`CommandPolicy`**: Enforces strict binary allowlisting (`python.exe`, `git.exe`) and rejects shell interpreters (`cmd`, `powershell`, `pwsh`, `bash`, `sh`, `wsl`) or shell syntax operators (`|`, `>`, `<`, `&&`, `;`, `-c`).
- **`PathPolicy`**: Confines all file reads, writes, and process execution working directories to the assigned workspace root. Rejects path traversal (`..`) attempts.

### 2.6 Sandbox Layer (`ada.execution`)
- **`AppContainerSandbox`**: Launches processes inside a low-privilege Windows AppContainer profile.
- **`JobObject`**: Assigns spawned child processes to a Win32 Job Object using `AssignProcessToJobObject`. Forces process tree destruction via `TerminateJobObject` on cancellation or timeout.

### 2.7 Verification Layer (`ada.verification`)
- **`VerificationEngine`**: Evaluates `VerificationSpec` assertions (e.g. `file_exists`, `file_contains`, `command_check`). Requires BOTH process exit code 0 AND all verification checks to pass before marking a task as `COMPLETED`.

### 2.8 Persistence Layer (`ada.persistence`)
- **`SQLiteEventStore`**: Transactionally records requests, projects, plans, tasks, task results, and SSE events in SQLite database tables (`.ada/ada.db`). Restores incomplete request queues seamlessly upon startup.
