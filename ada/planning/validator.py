# type: ignore
"""
Phase 24: Plan Validator for ADA 0.3.
Enforces structural integrity, DAG dependency resolution, tool policy boundaries,
and path policy authorization prior to plan execution.
"""

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from ada.domain.intent import ExecutionIntent
from ada.domain.plan import AuthorizedPlanScope
from ada.planning.models import PlanValidationError, GoalDriftError, StructuredPlan, PlanStep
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

    def validate(
        self,
        plan: StructuredPlan,
        previous_plan: Optional[StructuredPlan] = None,
    ) -> None:
        """
        Validates the given StructuredPlan. Raises PlanValidationError or GoalDriftError if invalid.
        """
        if not plan or not isinstance(plan, StructuredPlan):
            raise PlanValidationError("Plan must be a valid StructuredPlan instance.")

        if previous_plan is not None:
            prev_hash = getattr(previous_plan, "goal_hash", None)
            new_hash = getattr(plan, "goal_hash", None)
            if prev_hash and new_hash and prev_hash != new_hash:
                raise GoalDriftError(
                    f"Goal Drift detected during replan! Previous goal_hash='{prev_hash}', "
                    f"New goal_hash='{new_hash}'. Replan rejected."
                )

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

        # 1b. AD-09: Validate AcceptanceCriterion uniqueness and step criterion_id traceability
        goal_domain = getattr(plan, "goal_domain", None)
        if goal_domain is not None and getattr(goal_domain, "criteria", None):
            known_crit_ids: Set[str] = set()
            for crit in goal_domain.criteria:
                cid = str(getattr(crit, "criterion_id", "") or "").strip()
                if not cid:
                    raise PlanValidationError("Goal AcceptanceCriterion must have a non-empty criterion_id.")
                if cid in known_crit_ids:
                    raise PlanValidationError(f"Duplicate AcceptanceCriterion ID '{cid}' found in plan goal.")
                known_crit_ids.add(cid)

            for step_id, step in step_map.items():
                for linked_cid in getattr(step, "criterion_ids", []) or []:
                    if linked_cid not in known_crit_ids:
                        raise PlanValidationError(
                            f"Step '{step_id}' references unknown AcceptanceCriterion ID '{linked_cid}'."
                        )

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

    def authorize(
        self,
        plan: StructuredPlan,
        intent: Optional[ExecutionIntent] = None,
    ) -> AuthorizedPlanScope:
        """
        Validates structural integrity and authorizes plan boundaries against ExecutionIntent.
        Ensures AuthorizedPlanScope ⊆ ExecutionIntent.
        Returns an immutable AuthorizedPlanScope instance.
        """
        # 1. Structural, DAG, Prohibited Tools & PathPolicy Validation
        self.validate(plan)

        effective_intent = intent or getattr(plan, "execution_intent", None)

        if effective_intent is None:
            raise PlanValidationError("Cannot authorize StructuredPlan without a governing ExecutionIntent.")

        if not plan.intent_id or not plan.intent_id.strip():
            raise PlanValidationError("Cannot authorize StructuredPlan without intent_id.")

        effective_intent_id = getattr(effective_intent, "intent_id", "")
        if plan.intent_id != effective_intent_id:
            raise PlanValidationError(
                f"StructuredPlan intent_id '{plan.intent_id}' does not match ExecutionIntent intent_id '{effective_intent_id}'."
            )

        # 2. Check ExecutionIntent tool boundaries
        allowed_tools_intent = getattr(effective_intent, "allowed_tools", None)
        if allowed_tools_intent is not None and len(allowed_tools_intent) > 0:
            allowed_set = set(str(t).strip().lower() for t in allowed_tools_intent)
            for step in plan.steps:
                for tool_name in step.allowed_tools:
                    clean_tool = str(tool_name).strip().lower()
                    if clean_tool not in allowed_set:
                        raise PlanValidationError(
                            f"Step '{step.id}' requests tool '{clean_tool}' outside ExecutionIntent allowed_tools."
                        )

        # 3. Check read-only / mutation constraints
        if getattr(effective_intent, "read_only", False) or not getattr(effective_intent, "mutation_allowed", True):
            for step in plan.steps:
                for tool_name in step.allowed_tools:
                    clean_tool = str(tool_name).strip().lower()
                    if clean_tool in {"file_write", "write_file", "apply_patch", "delete_file", "execute_command"}:
                        raise PlanValidationError(
                            f"Step '{step.id}' requests mutating tool '{clean_tool}' under read-only ExecutionIntent."
                        )

        # 4. Check ExecutionIntent target paths boundaries
        target_paths_intent = getattr(effective_intent, "target_paths", ())
        if target_paths_intent and len(target_paths_intent) > 0:
            from ada.security.policy_engine import _is_contained_in_scope_paths
            allowed_paths = frozenset(str(p).strip() for p in target_paths_intent if str(p).strip())
            ws_root = self.workspace or Path.cwd()
            for step in plan.steps:
                for path_str in step.affected_paths:
                    clean_path = str(path_str).strip()
                    if clean_path:
                        if not _is_contained_in_scope_paths(clean_path, allowed_paths, ws_root):
                            raise PlanValidationError(
                                f"Step '{step.id}' references path '{clean_path}' outside ExecutionIntent target_paths."
                            )

        # 5. Compute AuthorizedPlanScope: AuthorizedPlanScope ⊆ ExecutionIntent
        requested_tools = frozenset(
            str(t).strip().lower() for step in plan.steps for t in step.allowed_tools if str(t).strip()
        )
        requested_paths = frozenset(
            str(p).strip() for step in plan.steps for p in step.affected_paths if str(p).strip()
        )

        max_steps = self.max_steps
        if effective_intent is not None and hasattr(effective_intent, "max_steps"):
            max_steps = min(self.max_steps, getattr(effective_intent, "max_steps", self.max_steps))

        return AuthorizedPlanScope(
            plan_id=plan.plan_id,
            intent_id=plan.intent_id,
            plan_revision=getattr(plan, "revision", 0),
            authorized_tools=requested_tools,
            authorized_paths=requested_paths,
            max_steps_authorized=max_steps,
            authorized_at=datetime.now(timezone.utc).isoformat(),
        )
