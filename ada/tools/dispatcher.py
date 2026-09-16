from typing import Any, Dict, List, Optional

from ada.security.capabilities import Capability
from ada.security.modes import get_tool_capability
from ada.security.permissions import Policy
from ada.security.policy_engine import AbstractPolicyEngine, PolicyEvaluationContext, PolicyVerdict
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.definitions import ToolApprovalRequirement, ToolCapability, ToolDefinition, ToolEffect
from ada.tools.registry import ToolRegistry, UnknownToolError
from ada.tools.validation import ToolInputError, validate_input

# DERIVED LEGACY COMPATIBILITY: Mapping from canonical capability to legacy permissions.Capability
# Strictly used for backward compatibility when policy_engine is None.
_CANONICAL_TO_LEGACY_CAP: Dict[ToolCapability, Capability] = {
    ToolCapability.FS_READ: Capability.READ_FILES,
    ToolCapability.FS_WRITE: Capability.WRITE_FILES,
    ToolCapability.FS_DELETE: Capability.WRITE_FILES,
    ToolCapability.PROCESS_SPAWN: Capability.EXECUTE_COMMANDS,
    ToolCapability.PROCESS_KILL: Capability.EXECUTE_COMMANDS,
    ToolCapability.VCS_READ: Capability.USE_GIT,
    ToolCapability.VCS_MUTATE: Capability.USE_GIT,
    ToolCapability.NET_OUTBOUND: Capability.ACCESS_NETWORK,
}


def _resolve_legacy_capability(definition: ToolDefinition) -> Optional[Capability]:
    """Deterministically projects canonical capabilities to legacy Capability enum."""
    targets = {
        _CANONICAL_TO_LEGACY_CAP[cap]
        for cap in definition.capabilities
        if cap in _CANONICAL_TO_LEGACY_CAP
    }
    if len(targets) == 1:
        return next(iter(targets))
    return None


class ToolDispatcher:
    MUTATING_TOOLS = {"write_file", "apply_patch", "delete_file", "unlink", "create_file"}
    BLOCKED_TOOLS = {"rename", "move", "rmdir", "chmod", "git_add", "git_commit", "git_checkout"}

    def __init__(
        self,
        registry: ToolRegistry,
        policy: Policy,
        approvals: ApprovalManager,
        audit: AuditLog,
        checkpoint_manager: Optional[Any] = None,
        policy_engine: Optional[AbstractPolicyEngine] = None,
        active_mode: str = "CODE",
        active_session_id: str = "",
    ) -> None:
        self.registry = registry
        self.policy = policy
        self.approvals = approvals
        self.audit = audit
        self.checkpoint_manager = checkpoint_manager
        self.policy_engine = policy_engine
        self.active_mode = active_mode
        self.active_session_id = active_session_id

    def definitions(self) -> List[Dict[str, Any]]:
        return self.registry.definitions()

    def dispatch(self, name: str, arguments: dict[str, Any]) -> Any:
        # 1. Pre-filter fail-closed for blocked tools in MVP
        if name in self.BLOCKED_TOOLS:
            self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"denied: tool {name} blocked in Phase 6 MVP", False)
            raise PermissionError(f"Tool '{name}' is explicitly blocked in Phase 6 MVP")

        # 2. Canonical Identity Resolution
        if self.registry.has(name):
            definition: Optional[ToolDefinition] = self.registry.get_definition(name)
        else:
            # DERIVED LEGACY COMPATIBILITY: Fallback only for legacy policy tests passing mock tools (e.g. write_file)
            if self.policy_engine and get_tool_capability(name, arguments) is not None:
                definition = None
            else:
                err = UnknownToolError(f"Tool '{name}' is not registered in ToolRegistry.")
                self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"unknown tool: {err}", False)
                raise err

        # 3. Input Validation against Canonical Argument Schema
        if definition is not None:
            try:
                validate_input(definition.argument_schema, arguments)
            except ToolInputError as error:
                self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"invalid input: {error}", False)
                raise

        # 4. Central Authorization via PolicyEngine
        if self.policy_engine:
            eval_ctx = PolicyEvaluationContext(
                session_id=self.active_session_id,
                active_mode=self.active_mode,
                workspace_root=self.policy.workspace_root,
                action_name=name,
                arguments=arguments if isinstance(arguments, dict) else {},
            )
            decision = self.policy_engine.evaluate(eval_ctx)

            if decision.verdict == PolicyVerdict.DENY:
                self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"denied by PolicyEngine: {decision.reason}", False)
                raise PermissionError(f"Action '{name}' denied by PolicyEngine in mode '{self.active_mode}': {decision.reason}")

            if decision.verdict == PolicyVerdict.ASK_APPROVAL:
                approved_by_host = self.approvals.request(
                    name,
                    arguments if isinstance(arguments, dict) else {},
                    session_id=self.active_session_id,
                )
                if not approved_by_host:
                    self.audit.record(name, arguments if isinstance(arguments, dict) else {}, "denied: user approval rejected", False)
                    raise PermissionError(f"User rejected approval for '{name}' in mode '{self.active_mode}'")

        # If definition is None, tool only existed as a mock for PolicyEngine test fixture
        if definition is None:
            raise UnknownToolError(f"Tool '{name}' has no registered implementation in ToolRegistry.")

        # 5. Legacy Static-Policy and Approval Fallback (strictly when policy_engine is None)
        approved = True
        if not self.policy_engine:
            legacy_cap = _resolve_legacy_capability(definition)
            if legacy_cap and not self.policy.allows(legacy_cap):
                self.audit.record(name, arguments if isinstance(arguments, dict) else {}, "denied: capability", False)
                raise PermissionError(f"Capability denied: {legacy_cap}")

            needs_policy_appr = self.policy.needs_approval(legacy_cap) if legacy_cap else False
            needs_tool_appr = (definition.approval == ToolApprovalRequirement.ALWAYS)
            approved = not (needs_policy_appr or needs_tool_appr) or self.approvals.request(
                name,
                arguments if isinstance(arguments, dict) else {},
                session_id=self.active_session_id,
            )
            if not approved:
                self.audit.record(name, arguments if isinstance(arguments, dict) else {}, "denied: approval", False)
                raise PermissionError(f"Approval required for tool: {name}")

        # 6. Canonical Mutation Detection & Checkpoint Pre-Mutation
        is_mutating = definition.is_mutating
        target_path_str = None
        if self.checkpoint_manager and is_mutating:
            target_path_str = arguments.get("path") or arguments.get("file_path") or arguments.get("target")
            if target_path_str:
                snap_res = self.checkpoint_manager.prepare_mutation(path=str(target_path_str))
                if not snap_res.success:
                    self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"denied: checkpoint {snap_res.error}", False)
                    raise PermissionError(f"Checkpoint prepare_mutation failed for path '{target_path_str}': {snap_res.error}")

        # 7. Canonical Handler Resolution & Physical Execution
        try:
            handler = self.registry.get_handler(name)
            if callable(handler):
                result = handler(**arguments)
            elif hasattr(handler, "execute"):
                # DERIVED LEGACY COMPATIBILITY: Fallback only for legacy BaseTool test objects
                from ada.tools.base import ToolRequest
                res = handler.execute(ToolRequest(name=name, arguments=arguments))
                result = res.output if getattr(res, "success", True) else getattr(res, "error", str(res))
            else:
                raise RuntimeError(f"Tool {name} has no executable handler")
        except Exception as error:
            metadata = error.audit_metadata() if hasattr(error, "audit_metadata") else None
            self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"error: {error}", approved, metadata)
            raise

        # 8. Post-Mutation Checkpoint Record
        if self.checkpoint_manager and is_mutating and target_path_str:
            from ada.checkpoint.models import FileOperation
            is_delete = (ToolEffect.WORKSPACE_DELETE in definition.effects) or (name in ("delete_file", "unlink"))
            op = FileOperation.DELETED if is_delete else FileOperation.MODIFIED
            self.checkpoint_manager.record_post_mutation(path=str(target_path_str), operation=op)

        # 9. Success Audit and Return
        metadata = result.audit_metadata() if hasattr(result, "audit_metadata") else None
        self.audit.record(name, arguments if isinstance(arguments, dict) else {}, "success", approved, metadata)
        return result
