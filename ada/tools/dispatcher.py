from typing import Any, Optional

from ada.security.permissions import Policy
from ada.security.policy_engine import AbstractPolicyEngine, PolicyEvaluationContext, PolicyVerdict
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.registry import ToolRegistry
from ada.tools.validation import ToolInputError, validate_input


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

    def definitions(self) -> list[dict[str, object]]:
        return self.registry.definitions()

    def dispatch(self, name: str, arguments: dict[str, Any]) -> Any:
        if name in self.BLOCKED_TOOLS:
            self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"denied: tool {name} blocked in Phase 6 MVP", False)
            raise PermissionError(f"Tool '{name}' is explicitly blocked in Phase 6 MVP")

        approved = True


        # --- FASE 7: POLICY ENGINE EVALUATION (BEFORE MUTATION / CHECKPOINT / I/O) ---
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

        try:
            tool = self.registry.get(name)
        except Exception as error:
            self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"unknown tool: {error}", False)
            raise
        try:
            validate_input(tool.input_schema, arguments)
        except ToolInputError as error:
            self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"invalid input: {error}", False)
            raise

        capability = getattr(tool, "capability", None)
        if capability and not self.policy.allows(capability):
            self.audit.record(name, arguments, "denied: capability", False)
            raise PermissionError(f"Capability denied: {capability}")

        if not self.policy_engine:
            requires_appr = getattr(tool, "requires_approval", None)
            needs_tool_approval = requires_appr(arguments) if requires_appr else False
            needs_policy_appr = self.policy.needs_approval(capability) if capability else False
            approved = not (needs_policy_appr or needs_tool_approval) or self.approvals.request(
                name,
                arguments,
                session_id=self.active_session_id,
            )
            if not approved:
                self.audit.record(name, arguments, "denied: approval", False)
                raise PermissionError(f"Approval required for tool: {name}")



        # Checkpoint execution boundary for workspace mutating operations (ONLY REACHED IF POLICYENGINE ALLOWS / ASK_APPROVAL RESOLVED)
        target_path_str = None
        if self.checkpoint_manager and name in self.MUTATING_TOOLS:
            target_path_str = arguments.get("path") or arguments.get("file_path") or arguments.get("target")
            if target_path_str:
                snap_res = self.checkpoint_manager.prepare_mutation(path=str(target_path_str))
                if not snap_res.success:
                    self.audit.record(name, arguments, f"denied: checkpoint {snap_res.error}", False)
                    raise PermissionError(f"Checkpoint prepare_mutation failed for path '{target_path_str}': {snap_res.error}")

        try:
            executor_fn = getattr(tool, "executor", None)
            if executor_fn and callable(executor_fn):
                result = executor_fn(**arguments)
            elif hasattr(tool, "execute"):
                from ada.tools.base import ToolRequest
                res = tool.execute(ToolRequest(name=name, arguments=arguments))
                result = res.output if res.success else res.error
            else:
                raise RuntimeError(f"Tool {name} has no executable handler")
        except Exception as error:
            metadata = error.audit_metadata() if hasattr(error, "audit_metadata") else None
            self.audit.record(name, arguments, f"error: {error}", approved, metadata)
            raise

        if self.checkpoint_manager and name in self.MUTATING_TOOLS and target_path_str:
            from ada.checkpoint.models import FileOperation
            op = FileOperation.DELETED if name in ("delete_file", "unlink") else FileOperation.MODIFIED
            self.checkpoint_manager.record_post_mutation(path=str(target_path_str), operation=op)

        metadata = result.audit_metadata() if hasattr(result, "audit_metadata") else None
        self.audit.record(name, arguments, "success", approved, metadata)
        return result
