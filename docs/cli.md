# ADA Developer CLI Interface Documentation (Phase 12.7)

## Overview

The **ADA Developer CLI Interface** provides a modern, decoupled command-line user interface for interacting with ADA. It functions strictly as a **Service Consumer** over the Transport Layer, maintaining clear architectural boundaries:

```text
               USER / TERMINAL
                      │
                      ▼
                   ADA CLI
             (ada/interface/cli.py)
                      │
                      ▼
            Transport Client Layer
      (DirectTransportClient / HTTPTransportClient)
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
                     CORE
```

---

## Architectural Guarantees & Security Boundary

1. **No Core Duplication**: The CLI contains zero business logic for planning, orchestration, task execution, sandbox management, or process termination.
2. **No Direct Execution Primitives**: The CLI strictly imports no execution modules (`subprocess`, `Win32JobManager`, `SandboxManager`, `CommandSpec`, `GitTool`).
3. **No Process Termination Bypass**: Pressing `Ctrl+C` or running `ada cancel` sends a cancellation request to `ServiceRuntime.cancel()`, which cooperatively propagates down to `Win32JobManager.terminate()` via `CancellationSignal`.
4. **Transport Decoupling**: Communicates via `DirectTransportClient` (in-memory adapter) for zero-latency local CLI execution, or via `HTTPTransportClient` for remote REST/SSE servers.

---

## Usage & Commands

### Installation & Execution

Run ADA CLI directly via Python module:
```bash
python -m ada --help
```
or via the subcommand interface:
```bash
python -m ada.interface.cli --help
```

---

### Global Options

| Option | Description | Default |
|---|---|---|
| `--server SERVER` | URL of remote ADA HTTP Transport server | In-memory local runtime |
| `--token TOKEN` | Development authentication token | `dev-token-a` |
| `--version` | Display version information | `0.1` |
| `-h, --help` | Display help menu | - |

---

### Commands Reference

#### 1. `ada run "<objective>"`
Submits an objective for execution, streams live events in real-time, and displays the final result summary.

```bash
python -m ada run "Create a hello.py script in workspace" --workspace C:\AI-Agent\workspace
```

- **Options**:
  - `-w, --workspace PATH`: Target workspace directory (default: current working directory).
  - `--request-id ID`: Optional explicit request identifier.
- **Ctrl+C Handling**: Traps `KeyboardInterrupt`, sends a cancellation request to `Runtime.cancel()`, waits for process destruction, and exits with code `4` (`EXIT_CANCELLED`).

---

#### 2. `ada status <request_id>`
Queries current request status and details.

```bash
python -m ada status req_0e028d329739
```

- **Output Example**:
  ```text
  ADA Request Status
  --------------------------------------------------
  Request ID:             req_0e028d329739
  Status:                 RUNNING
  Workspace:              C:\AI-Agent\workspace
  Owner:                  dev-principal-a
  Cancellation Requested: False
  --------------------------------------------------
  ```

---

#### 3. `ada events <request_id> [--after N]`
Retrieves historical events produced during request execution.

```bash
python -m ada events req_0e028d329739 --after 2
```

---

#### 4. `ada result <request_id>`
Displays the structured execution result of a completed or failed request.

```bash
python -m ada result req_0e028d329739
```

---

#### 5. `ada cancel <request_id>`
Requests immediate cancellation of an active execution.

```bash
python -m ada cancel req_0e028d329739
```

---

#### 6. `ada version`
Displays CLI and Service Contract versions.

```bash
python -m ada version
```

---

## Exit Codes

| Code | Constant | Meaning |
|---|---|---|
| `0` | `EXIT_SUCCESS` | Operation or request completed successfully |
| `1` | `EXIT_FAILURE` | Application or core request execution failed (`FAILED`) |
| `2` | `EXIT_INVALID_USAGE` | Invalid CLI arguments or non-existent workspace path |
| `3` | `EXIT_NOT_FOUND` | Request ID not found (`REQUEST_NOT_FOUND`) |
| `4` | `EXIT_CANCELLED` | Request execution was cancelled by user (`CANCELLED`) |
| `5` | `EXIT_BLOCKED` | Request was blocked by security policy (`BLOCKED`) |

---

## Current Limitations & Future Roadmap

- **Interactive Prompts**: Current CLI is non-interactive stream watcher; interactive confirmation prompts will be integrated in Phase 12.8.
- **Coloring**: Output uses plain text ASCII symbols (`[+]`, `[>]`, `[!]`, `[-]`) for 100% compatibility with Windows CMD and PowerShell without external color libraries.
