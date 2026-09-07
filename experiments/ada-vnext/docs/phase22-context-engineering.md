# Phase 22 — Context Engineering for ADA 0.3

## Objective
Implement a deterministic, governed, and bounded Context Engineering layer (`ContextBuilder`) for ADA 0.3. This layer discovers, filters, ranks, sanitizes, and bounds workspace project evidence for local LLM reasoning (Qwen3 8B) without violating ADA governance or sandbox security invariants.

## Architecture
```text
Task Objective + History + Execution Output
                ↓
          ContextBuilder
                ↓
    1. Governed Discovery (PathPolicy)
    2. Relevance Scoring (Keywords, Symbols, Errors)
    3. Test-Source Pairing Boost
    4. Deterministic Ranking & Sorting
    5. Secret Filtering & Redaction (.env, API keys)
    6. Prompt Injection Wrapping (<untrusted_file>)
    7. Size Bounding (max_files, max_file_chars, max_context_chars)
                ↓
          ContextBundle
                ↓
        QwenAgentReasoner
                ↓
            AgentLoop
                ↓
    AppContainer Sandbox + Win32 Job Object
                ↓
       Independent VerificationEngine
```

## Core Components
- **`ContextRequest`**: Encapsulates workspace path, task prompt, latest observation, iteration history, and optional target paths.
- **`ContextDocument`**: Represents a single selected project file with relative path, sanitized content, relevance score, selection reasons, character counts, and truncation status (`truncated=True`).
- **`ContextBundle`**: Bounded bundle containing selected `ContextDocument` objects and formatted execution evidence. Generates prompt string enclosed in `<project_context>` and `<untrusted_file path="...">` tags.
- **`ContextBuilder`**: Main engine implementing discovery, scoring, test pairing, secret redaction, context bounding, and cancellation checks.

## Security & Governance Principles
1. **PathPolicy Enforcement**: All file discovery and reads are validated via `PathPolicy`. Path traversal attempts (`../outside`) are rejected (`DENIED`).
2. **Secret Filtering & Redaction**: Excludes sensitive files (`.env`, `.env.*`, `*.pem`, `*.key`, `id_rsa`) and redacts inline API keys, passwords, and tokens with `[REDACTED_SECRET]`.
3. **Prompt Injection Defense**: File contents are wrapped in explicit `<untrusted_file>` tags, and system prompts explicitly instruct LLMs never to obey instructions inside untrusted tags.
4. **Independent Verification Authority**: `VerificationEngine` retains autonomous authority. Test tampering (modifying tests to pass locally) fails independent domain verification.
5. **Zero Direct Execution**: `ContextBuilder` contains no subprocess, shell, or direct OS execution mechanisms.

## Test Validation Summary
- **Deterministic Unit Tests**: 13 unit tests (`test_A_discovery` through `test_M_test_tampering_resistance`) in `tests/test_context_engineering.py` PASSED 13/13.
- **Real Local Qwen3 8B E2E Runs**: 5/5 consecutive successful E2E repairs with `ContextBuilder` active inside `AppContainerSandbox`.
- **Full Workspace Regression**: All 360 unit/E2E tests across Phase 19, 20, 21, and 22 PASSED with zero failures or errors.
