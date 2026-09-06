# ADA 0.2.0 — SECURITY & CONFINEMENT DOCUMENTATION

## 1. COMMAND GOVERNANCE (`CommandPolicy`)

ADA 0.2.0 implements strict command-level governance to prevent prompt injection and arbitrary command execution vulnerabilities:

- **Executable Allowlisting**: Only explicitly approved binaries (e.g., `python.exe`, `git.exe`, `pytest.exe`) are permitted.
- **Forbidden Interpreters**: Calls to `cmd`, `cmd.exe`, `powershell`, `powershell.exe`, `pwsh`, `pwsh.exe`, `bash`, `sh`, or `wsl` are **blocked and audited at the policy boundary** before process invocation.
- **Shell Syntax Blocking**: Command arguments containing shell operators (`|`, `>`, `<`, `&&`, `;`, `-c`, `$(...)`) are rejected.
- **Direct Invocation**: All process launches set `shell=False` to bypass Windows `cmd.exe` interpretation.

---

## 2. WORKSPACE CONFINEMENT (`PathPolicy`)

- **Workspace Root Binding**: Every `ServiceRequest` is bound to a single workspace root directory (e.g., `C:\AI-Agent\experiments\mini-production-13\projects\...`).
- **Traversal Prevention**: Relative path traversal sequences (`..\`, `../`) and absolute paths referencing locations outside the workspace root trigger immediate `WorkspaceViolationError` exceptions.
- **CWD Confinement**: Process `cwd` must be inside the workspace root.

---

## 3. OS PROCESS ISOLATION

### Win32 Job Objects
- **Process Tree Binding**: Every child process created by `TaskExecutor` is immediately registered to a dedicated Win32 Job Object using `AssignProcessToJobObject`.
- **Active Cancellation**: Triggering `cancel()` invokes `TerminateJobObject(hJob, exit_code)`, killing the main process and all grandchild processes within `<60ms`.
- **Leak Prevention**: Eliminates orphan compiler processes, server handles, or background loops.

### Windows AppContainer Sandbox
- **Low Privilege SID**: Process tokens execute under an AppContainer SID with zero access to user profile credentials, SAM, or registry hives.

---

## 4. NETWORK & GIT SECURITY

- **Network Policy**: Network requests outside local host endpoints are restricted by default.
- **Git Restrictions**: Destructive Git operations (`git reset --hard`, `git clean -fd`, `git restore`, `git push --force`) are blocked by policy.

---

## 5. SECRET REDACTION & AUDITING

- **Environment Isolation**: Child processes do not inherit host environment variables containing API keys or user credentials.
- **Audit Logs**: All tool executions and security violations are logged transactionally to `.ada/audit.jsonl` with automatic credential redaction.
