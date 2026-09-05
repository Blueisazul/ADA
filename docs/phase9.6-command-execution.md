# Phase 9.6: Structured Command Execution

Status: implemented as a portable execution redesign; OS-level sandboxing remains future work.

## Final flow

```text
Model
  -> AgentLoop
  -> ToolDispatcher
  -> validation
  -> Capability / Policy
  -> Approval
  -> CommandSpec
  -> shell=False
  -> controlled environment
  -> process execution
  -> Audit
```

## Changes

- Production no longer uses `shell=True`.
- The shell tool contract is `executable + arguments + network_mode`; it no longer accepts a command string.
- `CommandSpec` separates executable, arguments, workspace, environment, timeout, network mode and resource limits.
- `run_tests` is a typed Python unittest executor for the current real use case.
- Git remains a separate typed executor and cannot be invoked through the generic command tool.
- `cmd.exe`, PowerShell, `pwsh`, Node, Python `-c`, Python launcher aliases, Git, shell syntax, redirection and chaining are rejected by the generic command policy.
- The child environment removes provider secrets, language injection variables, and proxy variables when `network_mode=deny`.
- Executable resolution uses the selected Python interpreter for `python`; arbitrary workspace-local executables are not accepted as a fallback.
- stdout/stderr are bounded, timeout and duration are recorded, and truncation is explicit.

## Security boundary that is not claimed

This phase does **not** provide an OS-level sandbox.

`CommandSpec`, `shell=False`, executable policy, environment filtering, workspace validation and approval are authorization and execution controls. They do not prevent an allowed executable from accessing arbitrary readable paths, opening sockets, or spawning children. `cwd` remains only the initial directory.

The following are future isolation work and are intentionally not implemented here:

- Windows Job Objects;
- AppContainer/LPAC;
- Restricted Tokens;
- Windows Sandbox;
- filesystem ACL/reparse-point enforcement for child processes;
- OS-level network enforcement;
- complete process-tree cancellation.

## Compatibility tradeoff

Generic shell conveniences such as pipes, redirects, command chaining, PowerShell, `cmd`, arbitrary inline Python and Git commands are no longer supported. Tests use `run_tests` or structured Python arguments. Git uses its typed `GitTool` exclusively.
