# ADA — AGENT DEVELOPER ARCHITECTURE

> **Version**: `0.2.0` (`STABLE`)  
> **Git Commit**: `f29e467`  
> **License**: MIT (See [NOTICE.md](NOTICE.md))  

---

## 1. WHAT IS ADA?

**ADA (Agent Developer Architecture)** is an autonomous, deterministic, and secure software engineering execution platform built from the ground up to execute multi-task software build, test, and refactoring objectives safely on host operating systems.

ADA 0.2.0 combines structured **DAG planning**, **strict policy governance**, **native OS process isolation (Windows AppContainer & Win32 Job Objects)**, and **SQLite event persistence** to guarantee that agent-generated software tasks run deterministically without process leaks, unconfined shell escapes, or false completions.

---

## 2. WHAT PROBLEM DOES ADA SOLVE?

Traditional AI agent runners suffer from critical operational flaws:
- **Unconfined Shell Escapes**: Executing arbitrary shell strings (`cmd.exe /c`, `powershell.exe`) allowing prompt injections to break out of workspaces or modify host configurations.
- **False Task Completions**: Declaring a task "successful" simply because a process returned exit code 0, without verifying whether required output files or test suites actually passed.
- **Orphan Process Leaks**: Leaving background subprocesses, compilers, or dev servers running indefinitely when an agent task times out or is cancelled.
- **State Loss on Restart**: Losing request execution state, event streams, or task status if the runner crashes or restarts.

**ADA 0.2.0 solves all four problems by architecture:**
1. **0 Unconfined Shell Executions**: All commands pass through `CommandPolicy` and execute with `shell=False`.
2. **Strict Verification Gate**: Execution success != Verification success != Task completion.
3. **Win32 Job Object Confinement**: Active process trees are bound to OS Job Objects, enabling sub-60ms total process tree destruction on cancellation or timeout.
4. **SQLite Event Stream Persistence**: All requests, task states, and SSE event streams are persisted transactionally to disk and automatically recovered upon restart.

---

## 3. CURRENT CAPABILITIES (ADA 0.2.0 STABLE)

- **Autonomous Multi-Task Execution**: Builds CLI tools, REST APIs, and utility packages from high-level objectives.
- **Sub-60ms Active Process Cancellation**: Instantly terminates running tasks and all child processes using Win32 Job Objects.
- **Workspace Confinement**: Rejects parent path traversal (`..`) or absolute path access outside the assigned workspace root via `PathPolicy`.
- **Zero Third-Party Dependencies**: Built entirely on standard Python 3.13 stdlib and native Windows Win32 ctypes APIs.
- **Unified SSE Event Streaming**: Real-time event streaming (`REQUEST_ACCEPTED`, `PLANNING_STARTED`, `TASK_EXECUTING`, `VERIFICATION_SUCCESS`, `PROJECT_COMPLETED`).
- **Restart Recovery**: Restores pending/running task queues seamlessly upon service restart.

---

## 4. WHAT ADA 0.2.0 CANNOT DO YET (LIMITATIONS)

- **Closed-Loop LLM Code Reflection**: ADA 0.2.0 evaluates task failures deterministically (`FAILED` status), but does not yet contain an internal AST-level LLM reflection loop to self-edit broken code in a single turn without external re-submission (targeted for ADA 0.3).
- **Non-Windows OS Process Isolation**: Current process isolation leverages Win32 Job Objects and AppContainer APIs (Windows 10/11/Server native). POSIX cgroups v2 abstraction is planned for future versions.

---

## 5. GENERAL ARCHITECTURE

```text
Client (CLI / HTTPTransportClient)
       ↓
HTTPTransportAdapter / SSE Server
       ↓
ADAServiceRuntime
       ↓
ADAService
       ↓
PlannerEngine (DAG Decomposition)
       ↓
Orchestrator
       ↓
TaskExecutor
       ↓
Policy & Governance (CommandPolicy & PathPolicy)
       ↓
AppContainerSandbox & Win32 Job Object
       ↓
Isolated Host Process Execution
```

---

## 6. REQUIREMENTS

- **Operating System**: Windows 10, Windows 11, or Windows Server 2019/2022.
- **Runtime**: Python 3.13 (or 3.11+).
- **Dependencies**: **0 Third-Party Packages Required** (100% Python stdlib + Win32 ctypes).

---

## 7. INSTALLATION & QUICK START

```powershell
# 1. Clone the repository
git clone https://github.com/your-org/ada.git
cd ada

# 2. Verify installation and CLI
python -m ada --help
```

---

## 8. CLI USAGE

### Submit an Objective
```powershell
python -m ada run --objective "Construye una aplicacion CLI para gestionar tareas"
```

### Check Request Status
```powershell
python -m ada status --request-id <REQUEST_ID>
```

### Stream Events
```powershell
python -m ada events --request-id <REQUEST_ID>
```

### Get Detailed Result
```powershell
python -m ada result --request-id <REQUEST_ID>
```

### Cancel Active Request
```powershell
python -m ada cancel --request-id <REQUEST_ID>
```

---

## 9. RUNNING TEST SUITES

Run the core ADA 0.2.0 test suite:
```powershell
python -m unittest tests.test_core tests.test_planner tests.test_execution tests.test_verification tests.test_security tests.test_persistence tests.test_transport tests.test_service tests.test_e2e_vnext -v
```

Run syntax and compilation check:
```powershell
python -m compileall ada
```

---

## 10. ROADMAP FOR ADA 0.3

- **0.3-A — Development Loop**: Closed-loop observation, AST error diagnosis, automated code fix, and re-testing.
- **0.3-B — Autonomous Software Build**: Full multi-file repository creation from vague requirements.
- **0.3-C — Self-Development**: ADA 0.2.0 autonomously developing ADA 0.3 components in isolated worktrees.
- **0.3-D — Self-Evaluation**: Automated objective quality and security scoring.
- **0.3-E — Controlled Evolution**: Managed promotion flow with human-in-the-loop validation gates.
