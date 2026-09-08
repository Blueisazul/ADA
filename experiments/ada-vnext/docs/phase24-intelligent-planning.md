# Phase 24 — Intelligent Planning for ADA 0.3

## 1. Overview & Objective

Phase 24 establishes a **governed, structured, validated, executable, auditable, and recoverable planning system** for ADA 0.3.
Instead of reacting purely to individual error outputs iteration-by-iteration, ADA can now decompose high-level development goals into a Directed Acyclic Graph (DAG) of `PlanStep` nodes, validate the plan against security and dependency rules, execute steps sequentially via `AgentLoop`, and perform evidence-driven replanning when the plan is invalidated by real execution evidence.

The central governance rule of ADA is strictly maintained:

> **Qwen proposes. ADA governs. PlanExecutor coordinates. AgentLoop executes. VerificationEngine decides if it actually worked.**

---

## 2. Core Architecture & Components

```text
                         USER TASK
                             │
                             ▼
                        QwenPlanner
                             │
                             ▼
                     StructuredPlan
                             │
                             ▼
                      PlanValidator
                             │
                    ┌────────┴────────┐
                    │                 │
                  VALID             INVALID
                    │                 │
                    ▼                 ▼
              PlanExecutor          REJECT
                    │
                    ▼
                 AgentLoop
                    │
          ┌─────────┼─────────┐
          ▼         ▼         ▼
        Tools     Modify     Test
          │         │         │
          └─────────┼─────────┘
                    ▼
             VerificationEngine
                    │
                    ▼
                Step State
                    │
             ┌──────┴──────┐
             ▼             ▼
         Next Step     Plan Invalidation
                              │
                              ▼
                         Replanning
                              │
                              ▼
                         QwenPlanner
```

### 2.1 Core Contracts (`ada/planning/models.py`)
- **`PlanState`**: `DRAFT`, `VALIDATED`, `RUNNING`, `REPLANNING`, `COMPLETED`, `FAILED`, `CANCELLED`, `BLOCKED`.
- **`PlanStepState`**: `PENDING`, `READY`, `RUNNING`, `COMPLETED`, `FAILED`, `BLOCKED`, `CANCELLED`, `SKIPPED`.
- **`PlanStep`**: Represents an individual node with `id`, `objective`, `dependencies`, `status`, `allowed_tools`, `affected_paths`, `verification_criteria`, `attempts`, `last_error`, `result`.
- **`StructuredPlan`**: Aggregate plan object containing `plan_id`, `goal`, `steps`, `state`, `revision`, `created_at`, `updated_at`, `revisions` history, and `metadata`.
- **`PlanRevision`**: Audit record of replan revisions capturing previous plan state, reason, and triggering evidence.

### 2.2 Plan Validation (`ada/planning/validator.py`)
- **`PlanValidator`**:
  - Validates non-empty goals and step lists up to `max_steps` (default 10).
  - Validates step ID uniqueness and non-empty objectives.
  - Enforces DAG dependencies: rejects self-dependencies, unknown dependency IDs, and dependency cycles via topological DFS.
  - Enforces Tool Restrictions: rejects prohibited tool names (`shell`, `cmd`, `powershell`, `execute_command`, `run_shell`) and verifies registration in `ToolRegistry`.
  - Enforces Path Restrictions: validates `affected_paths` using `PathPolicy` (rejects traversal `..`, external paths).
  - Ensures non-empty verification criteria per step.

### 2.3 LLM Planner & Replanner (`ada/planning/planner.py`)
- **`QwenPlanner`**:
  - Uses `LLMClient` / `OllamaClient` to generate initial structured JSON plans.
  - Handles evidence-driven replanning via `replan(...)`, receiving bounded previous plan summaries, failed step info, and execution evidence.
  - Generates revised `StructuredPlan` with `revision = previous.revision + 1`.

### 2.4 Plan Execution Controller (`ada/planning/executor.py`)
- **`PlanExecutor`**:
  - Evaluates step eligibility (`READY` steps have `PENDING` status and all dependencies `COMPLETED`).
  - Executes ready steps sequentially through `AgentLoop`.
  - Restricts tools in runtime by creating step-scoped `ToolExecutor` intersections.
  - Propagates failures to dependent steps (`BLOCKED`).
  - Manages bounded replanning when execution fails and `revision < max_plan_revisions` (default 3).
  - Enforces `CancellationSignal` at plan and step boundaries.

---

## 3. Security Boundaries & Protections

1. **No Direct Subprocess/Process Execution**:
   - `Planner`, `PlanValidator`, and `PlanExecutor` contain NO calls to `subprocess.run`, `shell=True`, `os.system`, or direct Win32 process handles.
   - All code execution is strictly delegated to `AgentLoop` -> `TaskExecutor` -> `AppContainerSandbox` + `Win32JobManager`.
2. **Two-Layer Path Governance**:
   - `affected_paths` are validated by `PlanValidator` during plan creation and re-authorized by `PathPolicy` / `ModificationPolicy` during actual file operations.
3. **Runtime Tool Intersection**:
   - `allowed_tools` specified in a step can only *restrict* global tools, never expand them. Prohibited tools are rejected at validation and runtime.
4. **Test Tampering & Completion Authority**:
   - Step and Task completion remains strictly with `VerificationEngine`. Declarative criteria are inputs/hints, never authority.
5. **Prompt Injection Containment**:
   - External file contents and tool outputs are wrapped in XML tags (`<tool_observation>`, `<invalidation_evidence>`) as untrusted data.

---

## 4. Verification & Testing

The comprehensive test suite [`tests/test_intelligent_planning.py`](file:///C:/AI-Agent/worktrees/ada-0.3/tests/test_intelligent_planning.py) validates:
- Serialization & determinism of plans and steps.
- DAG dependency resolution, ready steps, cycle detection, self-dependency rejection.
- Structural validator edge cases (excess steps, prohibited tool names, path traversal).
- Sequential execution, failure propagation, state machine transitions.
- Evidence-driven replanning, revision history tracking, and `PLAN_REVISION_LIMIT`.
- Prompt injection defense, test tampering resistance, and cancellation signals.
- 5/5 real local Qwen3 8B consecutive E2E runs.
