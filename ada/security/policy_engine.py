from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Optional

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


class PolicyEngine(AbstractPolicyEngine):
    """
    ADA 0.4 Policy Engine.
    Deterministic governance engine that evaluates actions against active Mode rules and Capabilities.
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

        # Resolve capability
        cap = context.capability or get_tool_capability(context.action_name, context.arguments)

        # 2. Fail closed: Unknown capability
        if cap is None:
            return PolicyDecision(
                verdict=PolicyVerdict.DENY,
                reason=f"Tool '{context.action_name}' has no registered capability. Fail-closed enforcement.",
                action_name=context.action_name,
                mode=mode_str,
            )

        # 3. Check if capability is allowed in the mode
        if cap not in mode_def.allowed_capabilities:
            return PolicyDecision(
                verdict=PolicyVerdict.DENY,
                reason=f"Capability '{cap.value}' is prohibited in mode '{mode_str}'.",
                action_name=context.action_name,
                mode=mode_str,
                required_capability=cap.value,
            )

        # 4. Check if capability requires approval in the mode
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

        # 5. Default ALLOW for allowed capabilities not requiring approval
        return PolicyDecision(
            verdict=PolicyVerdict.ALLOW,
            reason=f"Action '{context.action_name}' with capability '{cap.value}' is allowed in mode '{mode_str}'.",
            action_name=context.action_name,
            mode=mode_str,
            required_capability=cap.value,
        )
