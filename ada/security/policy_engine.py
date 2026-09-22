from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, FrozenSet, Optional, Tuple

from ada.security.modes import Capability, ModeRegistry, get_tool_capability


class PolicyVerdict(str, Enum):
    ALLOW = "ALLOW"
    DENY = "DENY"
    ASK_APPROVAL = "ASK_APPROVAL"


@dataclass(frozen=True)
class PolicyEvaluationContext:

    session_id: str
    active_mode: str
    workspace_root: Path
    action_name: str
    capability: Optional[Capability] = None
    arguments: Dict[str, Any] = field(default_factory=dict)
    is_planned_step: bool = False
    intent_id: str = ""
    plan_id: str = ""
    plan_revision: int = 0
    authorized_scope: Optional[Any] = None
    target_paths: Tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class PolicyDecision:
    verdict: PolicyVerdict
    reason: str
    action_name: str
    mode: str
    required_capability: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


class AbstractPolicyEngine(ABC):
    @abstractmethod
    def evaluate(self, context: PolicyEvaluationContext) -> PolicyDecision:
        """Evaluates an action against active mode, capabilities, and static policy."""
        pass


def _is_contained_in_scope_paths(
    target_str: str,
    allowed_paths: FrozenSet[str],
    workspace_root: Path,
) -> bool:
    """
    Canonical path containment check using Path.relative_to().
    Prevents sibling prefix attacks (e.g. 'src_hacked' vs 'src') and traversal attempts ('..').
    """
    clean_target = str(target_str).strip()
    if not clean_target:
        return True

    parts = clean_target.replace("\\", "/").split("/")
    if ".." in parts:
        return False  # Path traversal sequence -> reject

    p = Path(clean_target)
    resolved_target = (workspace_root / p).resolve() if not p.is_absolute() else p.resolve()

    for allowed_str in allowed_paths:
        clean_allowed = str(allowed_str).strip()
        if not clean_allowed:
            continue
        ap = Path(clean_allowed)
        resolved_allowed = (workspace_root / ap).resolve() if not ap.is_absolute() else ap.resolve()
        try:
            resolved_target.relative_to(resolved_allowed)
            return True
        except ValueError:
            continue

    return False


class PolicyEngine(AbstractPolicyEngine):
    """
    ADA 0.4 Policy Engine.
    Deterministic governance engine that evaluates actions against active Mode rules,
    Capabilities, and AuthorizedPlanScope boundaries.
    Performs 0 physical I/O and executes 0 tools.
    """

    def __init__(self, static_policy: Optional[Any] = None) -> None:
        self.static_policy = static_policy

    def evaluate(self, context: PolicyEvaluationContext) -> PolicyDecision:
        mode_str = (context.active_mode or "").strip().upper()
        mode_def = ModeRegistry.get(mode_str)

        # 1. Fail closed: Unknown mode
        if mode_def is None:
            return PolicyDecision(
                verdict=PolicyVerdict.DENY,
                reason=f"Unknown mode '{context.active_mode}'. Fail-closed enforcement.",
                action_name=context.action_name,
                mode=context.active_mode,
            )

        # 2. Fail closed: Planned step state & scope consistency
        if context.is_planned_step and context.authorized_scope is None:
            return PolicyDecision(
                verdict=PolicyVerdict.DENY,
                reason="Action is marked as a planned step but no AuthorizedPlanScope was provided. Fail-closed enforcement.",
                action_name=context.action_name,
                mode=mode_str,
            )

        if not context.is_planned_step and context.authorized_scope is not None:
            return PolicyDecision(
                verdict=PolicyVerdict.DENY,
                reason="AuthorizedPlanScope provided for a non-planned step. Inconsistent state fail-closed.",
                action_name=context.action_name,
                mode=mode_str,
            )

        # 3. AuthorizedPlanScope Enforcement (if scope is attached)
        scope = context.authorized_scope
        if scope is not None:
            # a. Identity checks
            if not context.intent_id:
                return PolicyDecision(
                    verdict=PolicyVerdict.DENY,
                    reason="Planned action context missing independent caller intent_id. Fail-closed enforcement.",
                    action_name=context.action_name,
                    mode=mode_str,
                )

            if getattr(scope, "intent_id", None):
                if str(context.intent_id) != str(scope.intent_id):
                    return PolicyDecision(
                        verdict=PolicyVerdict.DENY,
                        reason=f"Context intent_id '{context.intent_id}' does not match AuthorizedPlanScope intent_id '{scope.intent_id}'. Fail-closed enforcement.",
                        action_name=context.action_name,
                        mode=mode_str,
                    )

            if context.plan_id and getattr(scope, "plan_id", None):
                if str(context.plan_id) != str(scope.plan_id):
                    return PolicyDecision(
                        verdict=PolicyVerdict.DENY,
                        reason=f"Context plan_id '{context.plan_id}' does not match AuthorizedPlanScope plan_id '{scope.plan_id}'. Fail-closed enforcement.",
                        action_name=context.action_name,
                        mode=mode_str,
                    )

            if hasattr(scope, "plan_revision") and context.plan_revision != getattr(scope, "plan_revision", 0):
                return PolicyDecision(
                    verdict=PolicyVerdict.DENY,
                    reason=f"Context plan_revision '{context.plan_revision}' does not match AuthorizedPlanScope plan_revision '{scope.plan_revision}'. Fail-closed enforcement.",
                    action_name=context.action_name,
                    mode=mode_str,
                )

            # b. Authorized Tools check
            clean_action = str(context.action_name).strip().lower()
            authorized_tools = getattr(scope, "authorized_tools", frozenset())
            if clean_action not in authorized_tools:
                return PolicyDecision(
                    verdict=PolicyVerdict.DENY,
                    reason=f"Action '{context.action_name}' is not in AuthorizedPlanScope allowed tools.",
                    action_name=context.action_name,
                    mode=mode_str,
                )

            # c. Authorized Paths check
            authorized_paths = getattr(scope, "authorized_paths", frozenset())
            if context.target_paths:
                for target_path in context.target_paths:
                    if not _is_contained_in_scope_paths(target_path, authorized_paths, context.workspace_root):
                        return PolicyDecision(
                            verdict=PolicyVerdict.DENY,
                            reason=f"Target path '{target_path}' is outside AuthorizedPlanScope allowed paths.",
                            action_name=context.action_name,
                            mode=mode_str,
                        )

        # Resolve capability
        cap = context.capability or get_tool_capability(context.action_name, context.arguments)

        # 4. Fail closed: Unknown capability
        if cap is None:
            return PolicyDecision(
                verdict=PolicyVerdict.DENY,
                reason=f"Tool '{context.action_name}' has no registered capability. Fail-closed enforcement.",
                action_name=context.action_name,
                mode=mode_str,
            )

        # 5. Check if capability is allowed in the mode
        if cap not in mode_def.allowed_capabilities:
            return PolicyDecision(
                verdict=PolicyVerdict.DENY,
                reason=f"Capability '{cap.value}' is prohibited in mode '{mode_str}'.",
                action_name=context.action_name,
                mode=mode_str,
                required_capability=cap.value,
            )

        # 6. Check if capability requires approval in the mode
        if cap in mode_def.approval_required_capabilities:
            auto_approve = False
            if self.static_policy and hasattr(self.static_policy, "auto_approve"):
                auto_approve = bool(self.static_policy.auto_approve)

            if auto_approve:
                return PolicyDecision(
                    verdict=PolicyVerdict.ALLOW,
                    reason=f"Capability '{cap.value}' allowed by auto-approve policy in mode '{mode_str}'.",
                    action_name=context.action_name,
                    mode=mode_str,
                    required_capability=cap.value,
                )

            return PolicyDecision(
                verdict=PolicyVerdict.ASK_APPROVAL,
                reason=f"Capability '{cap.value}' in mode '{mode_str}' requires explicit host approval.",
                action_name=context.action_name,
                mode=mode_str,
                required_capability=cap.value,
            )

        # 7. Default ALLOW for allowed capabilities not requiring approval
        return PolicyDecision(
            verdict=PolicyVerdict.ALLOW,
            reason=f"Action '{context.action_name}' with capability '{cap.value}' is allowed in mode '{mode_str}'.",
            action_name=context.action_name,
            mode=mode_str,
            required_capability=cap.value,
        )
