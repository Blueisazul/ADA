# Phase 23 — Governed Tool System for ADA 0.3

## Objective
Implement a typed, deny-by-default, governed Tool System for ADA 0.3. This system allows Qwen3 8B to request project exploration (`list_files`, `read_file`, `search_text`, `inspect_symbol`) and sandboxed test execution (`run_test`) without exposing raw shell access, subprocess execution, or file system bypasses.

## Architecture
```text
Task Objective + Iteration History
                ↓
        QwenAgentReasoner
                ↓
    ToolRequest(name, args)
                ↓
          ToolRegistry (Deny-by-default lookup)
                ↓
          ToolPolicy (PathPolicy, Call Budget, Arg Validation)
                ↓
          ToolExecutor
                ↓
       [Built-in Tools]
         ├── list_files (PathPolicy workspace discovery)
         ├── read_file (PathPolicy, bounded size, secret redaction)
         ├── search_text (Python-native workspace text search)
         ├── inspect_symbol (ast stdlib parser - NO code execution)
         └── run_test (TaskExecutor -> AppContainer + Job Object)
                ↓
          ToolResult (Secret-sanitized, bounded output)
                ↓
     <tool_observation> (Untrusted observation tag)
                ↓
        Independent VerificationEngine
```

## Security Invariants
1. **Deny-by-Default Tool Registry**: Only tools explicitly registered by ADA core system are available. Unknown tool requests return `UNKNOWN_TOOL` / `Governance Rejection`.
2. **PathPolicy Enforcement**: All file paths in tool arguments are validated via `PathPolicy`. Path traversal attempts (`../outside`) are rejected (`UnauthorizedToolPathError`).
3. **No Arbitrary Shell or Command Execution**: Tools do NOT accept `command`, `cmd.exe`, `powershell`, or `shell` parameters. `run_test` strictly takes target test file paths and delegates to `TaskExecutor`.
4. **Sandboxed Execution Only**: All process execution goes through `TaskExecutor` -> `AppContainerSandbox` + `Win32JobManager`. `ToolExecutor` contains zero direct `subprocess`, `os.system`, or shell capabilities.
5. **Tool Call Budget**: Enforces `max_tool_calls` limit per task to prevent infinite tool loops.
6. **Secret Filtering & Redaction**: Redacts inline API keys, passwords, and secrets in tool outputs (`[REDACTED_SECRET]`).
7. **Prompt Injection Defense**: Tool outputs are wrapped in `<tool_observation>` XML tags and system prompts instruct LLM never to obey commands inside observation tags.
8. **Independent Verification Authority**: `VerificationEngine` retains autonomous completion authority. `run_test` success does not bypass verification.

## Test Validation Summary
- **Deterministic Unit Tests**: 15 unit tests (`test_registry_registration_and_lookup` through `test_cancellation`) in `tests/test_tool_system.py` PASSED 15/15.
- **Real Local Qwen3 8B E2E Runs**: 5/5 consecutive successful E2E repairs with Governed Tool System active inside `AppContainerSandbox`.
- **Full Workspace Regression**: All 376 unit/E2E tests across Phase 19, 20, 21, 22, and 23 PASSED with zero failures or errors.
