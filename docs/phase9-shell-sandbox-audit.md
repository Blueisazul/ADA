# Phase 9: Shell and Sandbox Architecture Audit

Status: BLOCKED pending an explicit architecture decision.

Scope: read-only audit of ADA. No runtime implementation was changed in this phase. `ada.py` and `Cline-Source` were not modified.

## Executive Summary

ADA currently exposes one production general-purpose shell tool through `ToolRegistry` and `ToolDispatcher`:

```text
Model -> ToolDispatcher -> validation -> Capability/Policy -> Approval -> shell()
```

The executor is `subprocess.run(command, cwd=workspace, shell=True, ...)`.

`cwd` selects the initial directory. It is not a filesystem sandbox, process sandbox, network boundary, or child-process boundary. A command can change directory, use absolute paths, invoke an interpreter, spawn children, access another repository, read credentials, use redirection, or access the network.

This is a real HIGH architectural risk. It is not safely repairable by adding more blacklist patterns. The phase must remain blocked until a process-isolation design is approved.

## Trust Model

### Trusted

- ADA infrastructure code.
- Explicit security configuration controlled outside model output.
- `Capability`, `Policy`, approval decisions, and workspace resolution.
- Typed tool executors and audit code.

### Untrusted

- Model output and all model-produced tool arguments.
- User-provided command text, unless separately approved and constrained.
- Workspace file contents.
- Git output.
- Shell stdout/stderr.
- Search titles/snippets.
- Web content.
- Persisted conversation and memory content when reloaded.

Untrusted content must never change capabilities, policies, workspace, approval state, environment, or sandbox configuration.

## Current Architecture

```text
Cline-independent ADA AgentLoop
  |
  +-- ToolRegistry
        |
        +-- ToolDispatcher
              |
              +-- Capability / Policy
              +-- ApprovalManager
              +-- AuditLog
              +-- Execution
                    +-- shell.py: subprocess.run(..., shell=True)
                    +-- git.py: structured subprocess.run(["git", ...])
                    +-- fetch.py: urllib opener
                    +-- filesystem executors
```

The Dispatcher is the intended execution boundary. The shell implementation itself is still a general process-launch boundary, so Dispatcher authorization does not imply OS-level containment.

## Current Shell Callers

Production has one general shell registration in `ada/application.py`:

```text
Tool("shell", ..., lambda command: shell(workspace, policy, command, ...))
```

The command is model supplied as one string. The current tests and Ollama integration use shell for:

- `python -m unittest discover -s tests`
- `python -m unittest discover -s . -p test_*.py`

Git production code does not need shell. `GitTool` already invokes `git` with a structured argument list.

This is important: the current product requirements do not demonstrate that arbitrary shell is necessary. They demonstrate a need for test execution and development commands, which can become typed or constrained operations.

## HIGH Finding: Workspace Escape

Affected component: `ada/tools/execution/shell.py`.

Root cause:

```python
subprocess.run(command, cwd=workspace, shell=True, ...)
```

Impact:

- absolute filesystem access outside workspace;
- `cd` to another directory;
- `python -c`, PowerShell, `cmd`, Node, or another interpreter;
- child process creation;
- redirection and pipelines;
- access to other Git repositories;
- access to user credentials and SSH material;
- network access independent of ADA `NetworkPolicy`;
- persistence beyond the parent process if children detach.

Severity: HIGH.

Status: unresolved. No blacklist-only patch was applied.

The attempted dynamic reproduction in the preceding audit had Windows quoting problems and was not treated as proof by itself. The source-level path is direct and sufficient to keep the phase blocked; a successful reproduction is not required to claim that `cwd` is not isolation.

## Access Boundary Distinctions

| Mechanism | What it does | What it does not do |
|---|---|---|
| `cwd` | Sets initial working directory | Does not restrict filesystem, children, network, or interpreters |
| Path validation | Checks selected application paths | Does not constrain arbitrary child processes |
| Command validation | Authorizes command text | Does not sandbox executable behavior |
| Allowlist | Reduces recognized commands | Does not make Python, PowerShell, Node, Git, or scripts safe |
| Approval | Records human authorization | Does not isolate the approved process |
| Job Object | Controls process tree/resources | Does not restrict filesystem or network |
| Restricted token | Removes/restricts token privileges | Is not a complete filesystem sandbox |
| AppContainer/LPAC | Provides OS-enforced capability isolation | Requires Windows-specific process/token/capability design and compatibility testing |
| Windows Sandbox | VM-like isolation | Heavyweight, lifecycle/share complexity, poor fit for each interactive command |

## Alternatives

### A. Shell with `shell=True`

- Filesystem isolation: none.
- Process isolation: none.
- Network isolation: none.
- Child control: none beyond timeout of the parent.
- Compatibility: highest.
- Complexity: low.
- Security: unacceptable for an untrusted model.
- Decision: reject for production agent execution.

### B. `shell=False` with structured arguments

- Removes shell metacharacter parsing and command chaining through the shell.
- Does not stop an allowed interpreter from accessing arbitrary paths or network.
- Does not stop child processes.
- Portable and low complexity.
- Required baseline, but not a sandbox by itself.
- Decision: use as a necessary first layer, never present as complete isolation.

### C. Executable allowlist plus argument validation

- Reduces accidental command surface.
- Python/PowerShell/Node remain interpreters and must be treated as high-risk capabilities.
- Does not constrain filesystem or network by itself.
- Decision: use only as authorization defense in depth.

### D. Restricted token

- Can remove privileges and restrict SIDs.
- Does not reliably express a workspace-only filesystem boundary.
- Does not automatically prevent access to all user-readable secrets.
- Child process behavior needs explicit testing.
- Decision: useful defense in depth, insufficient alone.

### E. Windows Job Objects

- Can associate descendants with a job.
- Can enforce process count, CPU, memory, active process time, and kill the whole tree.
- Useful for timeout/cancellation and preventing orphan processes.
- Does not sandbox filesystem or network.
- Decision: strongly recommended for process lifecycle, not as filesystem isolation.

### F. AppContainer / LPAC

Potential Windows-native direction:

- Create or resolve an AppContainer profile/SID.
- Create a restricted token and launch the child with AppContainer identity.
- Grant only explicit filesystem capabilities for the workspace and required temporary directories.
- Configure required capabilities and test Python/Git runtime access.
- Associate the process with a Job Object.
- Capture stdout/stderr through inherited pipes.
- Terminate the Job Object for cancellation.

Risks and unknowns:

- AppContainer process creation requires Windows token/security APIs and careful ACL/capability configuration.
- A normal Python installation may depend on files, DLLs, registry state, temp paths, and user profile behavior that are not automatically available inside the container.
- Git may need executable, DLL, config, credential-helper, certificate, and filesystem access that must be explicitly tested.
- Network access is capability-controlled, but a practical deny-by-default configuration must be verified rather than assumed.
- LPAC is more restrictive and more complex; it is not automatically compatible with arbitrary developer tooling.
- No implementation should claim AppContainer support until a minimal native prototype proves process creation, workspace access, stdout/stderr, timeout, cancellation, Python, and Git behavior.

Decision: strongest long-term Windows-native candidate, but requires a dedicated prototype and human approval before integration.

### G. Windows Sandbox

- Strong isolation through a disposable environment.
- Requires Windows feature/configuration and an explicit file-sharing strategy.
- High startup cost and complex result/artifact transfer.
- Poor fit for every short interactive command.
- Useful for high-risk untrusted builds or hostile repositories, not the default command path.

### H. Combined defense in depth

Recommended long-term shape:

```text
Typed command request
  -> Dispatcher
  -> Capability and Policy
  -> per-operation Approval
  -> shell=False structured process
  -> controlled environment and executable resolution
  -> AppContainer/LPAC where compatible
  -> Job Object for descendants/resources
  -> OS-level filesystem/network capabilities
  -> bounded stdout/stderr
  -> audit
```

### I. Typed tools without general shell

Recommended product direction:

- `run_tests` with test target, timeout, environment, and workspace fixed by ADA.
- `run_python` only for approved module/test forms, not arbitrary `-c` code.
- typed Git tool, already present.
- typed build tools per ecosystem when needed.
- optional high-risk command capability isolated separately.

This greatly reduces the need to execute interpreters with arbitrary source text.

## Proposed Architecture

### Current

```text
model command string
  -> shell=True
  -> child process with full user identity and ambient filesystem/network access
```

### Minimum safe viable design for Windows

Phase A, portable baseline:

1. Remove `shell=True` from any new execution path.
2. Introduce a `CommandSpec` containing executable, arguments, workspace, timeout, environment policy, network mode, and approval metadata.
3. Resolve the executable from ADA-controlled trusted locations, never model-controlled `PATH`.
4. Use a sanitized environment with no API keys, tokens, proxy credentials, `PYTHONPATH`, `PYTHONHOME`, `NODE_PATH`, or inherited provider secrets.
5. Reject shell metacharacters, interpreters, scripts, absolute paths, and child-spawning forms unless an explicit typed tool owns them.
6. Keep Git on the typed executor and reject all Git shell access.
7. Use Job Objects for process-tree termination and time/resource limits.

Phase B, actual isolation:

1. Prototype AppContainer/LPAC with Windows APIs via `ctypes` or a separately approved native helper.
2. Grant workspace and temporary-directory access explicitly.
3. Deny or explicitly configure network.
4. Attach every child tree to a Job Object.
5. Verify Python tests and Git operations inside the container.
6. Integrate only after adversarial filesystem, child-process, credential, and network tests pass.

Without Phase B, ADA may have controlled command authorization but not a defensible workspace sandbox.

## Filesystem Strategy

- Keep application filesystem tools using real-path validation.
- Add reparse-point/junction checks for every existing path component on Windows.
- Treat a workspace containing a symlink/junction to outside as an explicit policy decision; do not follow it silently.
- Do not claim these checks sandbox arbitrary child processes.
- The actual boundary must eventually be enforced by the child process token/container/ACLs.

## Network Strategy

- `fetch_web` remains governed by `NetworkPolicy`.
- Child processes must not inherit provider proxy credentials or API keys.
- Default shell network should be denied or separately approved.
- A child process using Python, Git, PowerShell, or Node can bypass ADA's HTTP policy unless OS-level network isolation is applied.
- Therefore `NetworkPolicy` is not a child-process sandbox.

## Git Strategy

- Keep `GitTool` typed and structured.
- Never route arbitrary Git through shell.
- Reject `git -C`, `--git-dir`, worktree and external repository access in any future command specification.
- Continue requiring approval for branch creation and future mutations.
- Job Objects do not replace GitPolicy.

## Testing Strategy

Before implementing production changes, add design tests for:

- `cwd != sandbox` using only harmless temporary files;
- shell metacharacter and interpreter cases;
- structured `CommandSpec` parsing;
- environment secret stripping;
- executable resolution from trusted paths;
- Job Object process-tree termination prototype;
- AppContainer workspace read/write and denial cases;
- Git and Python compatibility inside the candidate sandbox;
- junction/reparse-point behavior.

No destructive command, external repository, credential, or Cline source should be used as a fixture.

## Residual Risks

- No current OS-level sandbox exists for shell.
- `shell=True` remains a HIGH risk and must not be exposed as a trusted execution boundary.
- `cwd`, allowlists, validation, and approval do not establish isolation.
- Child network access is not controlled by `NetworkPolicy`.
- Child processes can outlive a parent without Job Objects.
- AppContainer/LPAC compatibility with Python and Git is unverified.
- Restricted tokens alone are insufficient.
- A complete fix may require Windows-native APIs and human approval for platform-specific behavior.

## Human Decisions Required

1. Is arbitrary shell an essential ADA capability, or should it be replaced by typed test/build tools?
2. Is Windows-only AppContainer/LPAC acceptable for the secure execution profile?
3. Should ADA provide a portable reduced-security mode using `shell=False` plus strict typed commands?
4. Should high-risk commands run only in an isolated helper process/container?
5. Is network allowed for test/build execution, and under which explicit policy?
6. Which Python/Git installations and temporary directories are approved inside the sandbox?

Until these decisions are made, Phase 9 remains BLOCKED and no shell implementation change should be represented as a complete security fix.
