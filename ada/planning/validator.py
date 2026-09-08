# type: ignore
"""
Phase 24: Plan Validator for ADA 0.3.
Enforces structural integrity, DAG dependency resolution, tool policy boundaries,
and path policy authorization prior to plan execution.
"""

from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from ada.planning.models import PlanValidationError, StructuredPlan, PlanStep
from ada.security.policy import PathPolicy, WorkspaceViolationError, PathTraversalError
from ada.tools.registry import ToolRegistry


PROHIBITED_TOOL_NAMES = frozenset({
    "shell",
    "cmd",
    "cmd.exe",
    "powershell",
    "execute_command",
    "run_shell",
    "terminal",
    "bash",
    "sh",
    "system",
    "exec",
    "eval",
})


class PlanValidator:
    """
    Independent validation layer for StructuredPlan instances.
    Rejects malformed, cyclic, unauthorized, or dangerous plans before execution.
    """

    def __init__(
        self,
        workspace: Optional[Path] = None,
        tool_registry: Optional[ToolRegistry] = None,
        path_policy: Optional[PathPolicy] = None,
        max_steps: int = 10,
    ) -> None:
        self.workspace = Path(workspace).resolve() if workspace else None
        self.tool_registry = tool_registry
        self.path_policy = path_policy or (PathPolicy(self.workspace) if self.workspace else None)
        self.max_steps = max_steps

    def validate(self, plan: StructuredPlan) -> None:
        """
        Validates the given StructuredPlan. Raises PlanValidationError if invalid.
        """
        if not plan or not isinstance(plan, StructuredPlan):
            raise PlanValidationError("Plan must be a valid StructuredPlan instance.")

        if not plan.goal or not plan.goal.strip():
            raise PlanValidationError("Plan goal must be a non-empty string.")

        if not plan.steps or len(plan.steps) == 0:
            raise PlanValidationError("Plan must contain at least one step.")

        if len(plan.steps) > self.max_steps:
            raise PlanValidationError(
                f"Plan step count ({len(plan.steps)}) exceeds maximum allowed steps ({self.max_steps})."
            )

        # 1. Validate step IDs and uniqueness
        step_ids: Set[str] = set()
        step_map: Dict[str, PlanStep] = {}

        for step in plan.steps:
            if not step.id or not step.id.strip():
                raise PlanValidationError("All plan steps must have a non-empty 'id'.")

            clean_id = step.id.strip()
            if clean_id in step_ids:
                raise PlanValidationError(f"Duplicate step ID '{clean_id}' found in plan.")

            if not step.objective or not step.objective.strip():
                raise PlanValidationError(f"Step '{clean_id}' must have a non-empty objective.")

            if not step.verification_criteria or len(step.verification_criteria) == 0:
                raise PlanValidationError(f"Step '{clean_id}' must specify non-empty verification_criteria.")

            step_ids.add(clean_id)
            step_map[clean_id] = step

        # 2. Validate dependencies & check for self-dependencies and unknown dependencies
        for step_id, step in step_map.items():
            for dep in step.dependencies:
                clean_dep = str(dep).strip()
                if clean_dep == step_id:
                    raise PlanValidationError(f"Step '{step_id}' cannot depend on itself.")
                if clean_dep not in step_ids:
                    raise PlanValidationError(
                        f"Step '{step_id}' references unknown dependency '{clean_dep}'."
                    )

        # 3. Validate DAG (Detect Cycles using DFS)
        visited: Set[str] = set()
        in_stack: Set[str] = set()

        def dfs_cycle_check(node: str, path: List[str]) -> None:
            visited.add(node)
            in_stack.add(node)
            path.append(node)

            for dep in step_map[node].dependencies:
                clean_dep = dep.strip()
                if clean_dep not in visited:
                    dfs_cycle_check(clean_dep, path)
                elif clean_dep in in_stack:
                    cycle_path = " -> ".join(path + [clean_dep])
                    raise PlanValidationError(f"Dependency cycle detected in plan: {cycle_path}")

            in_stack.remove(node)
            path.pop()

        for step_id in step_map:
            if step_id not in visited:
                dfs_cycle_check(step_id, [])

        # 4. Validate Tools & Prohibited Names
        for step_id, step in step_map.items():
            for tool_name in step.allowed_tools:
                clean_tool = str(tool_name).strip().lower()
                if clean_tool in PROHIBITED_TOOL_NAMES:
                    raise PlanValidationError(
                        f"Step '{step_id}' requests prohibited tool '{clean_tool}'."
                    )
                if self.tool_registry and not self.tool_registry.has(clean_tool):
                    raise PlanValidationError(
                        f"Step '{step_id}' requests unregistered tool '{clean_tool}'."
                    )

        # 5. Validate Affected Paths using PathPolicy
        for step_id, step in step_map.items():
            for path_str in step.affected_paths:
                clean_path = str(path_str).strip()
                if not clean_path:
                    continue

                if self.path_policy:
                    try:
                        self.path_policy.authorize(clean_path)
                    except (WorkspaceViolationError, PathTraversalError, ValueError) as err:
                        raise PlanValidationError(
                            f"Step '{step_id}' references unauthorized path '{clean_path}': {err}"
                        ) from err
