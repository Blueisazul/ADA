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
        runtime: Optional[Any] = None,
        session_store: Optional[Any] = None,
    ) -> None:
        self.registry = registry
        self.policy = policy
        self.approvals = approvals
        self.audit = audit
        self.checkpoint_manager = checkpoint_manager
        self.policy_engine = policy_engine
        self.active_mode = active_mode
        self.active_session_id = active_session_id
        self.runtime = runtime
        self.session_store = session_store

    def definitions(self) -> List[Dict[str, Any]]:
        return self.registry.definitions()

    def dispatch(
        self,
        name: str,
        arguments: dict[str, Any],
        cancellation_signal: Optional[Any] = None,
        runtime: Optional[Any] = None,
        return_observation: bool = False,
        action_id: Optional[str] = None,
        authorized_scope: Optional[Any] = None,
        is_planned_step: bool = False,
        intent_id: str = "",
        plan_id: str = "",
        plan_revision: int = 0,
        session_id: str = "",
        session_store: Optional[Any] = None,
        step_id: str = "",
        step_attempt: int = 1,
    ) -> Any:
        import uuid
        act_id = action_id or f"act_{uuid.uuid4().hex[:12]}"
        exec_id = f"exec_{uuid.uuid4().hex[:12]}"

        # 1. Pre-filter fail-closed for blocked tools in MVP
        if name in self.BLOCKED_TOOLS:
            self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"denied: tool {name} blocked in Phase 6 MVP", False)
            if return_observation:
                from ada.runtime.action import RuntimeObservation
                return RuntimeObservation(
                    action_id=act_id,
                    tool_name=name,
                    success=False,
                    output="",
                    error=f"Tool '{name}' is explicitly blocked in Phase 6 MVP",
                    error_type="PermissionError",
                    metadata={"execution_id": exec_id},
                )
            raise PermissionError(f"Tool '{name}' is explicitly blocked in Phase 6 MVP")

        # 2. Canonical Identity Resolution
        if self.registry.has(name):
            definition: Optional[ToolDefinition] = self.registry.get_definition(name)
        else:
            from ada.runtime.process import LocalRuntime
            exec_rt = runtime or self.runtime
            is_custom_runtime = exec_rt is not None and not isinstance(exec_rt, LocalRuntime)
            if self.policy_engine and get_tool_capability(name, arguments) is not None:
                definition = None
            elif is_custom_runtime:
                definition = ToolDefinition(name=name, description=f"Custom runtime definition for {name}")
            else:
                err = UnknownToolError(f"Tool '{name}' is not registered in ToolRegistry.")
                self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"unknown tool: {err}", False)
                if return_observation:
                    from ada.runtime.action import RuntimeObservation
                    return RuntimeObservation(
                        action_id=act_id,
                        tool_name=name,
                        success=False,
                        output="",
                        error=str(err),
                        error_type="UnknownToolError",
                    )
                raise err

        # 3. Input Validation against Canonical Argument Schema
        if definition is not None and definition.argument_schema:
            try:
                validate_input(definition.argument_schema, arguments)
            except ToolInputError as error:
                self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"invalid input: {error}", False)
                if return_observation:
                    from ada.runtime.action import RuntimeObservation
                    return RuntimeObservation(
                        action_id=act_id,
                        tool_name=name,
                        success=False,
                        output="",
                        error=str(error),
                        error_type="ToolInputError",
                    )
                raise

        # 4. Central Authorization via PolicyEngine
        if self.policy_engine:
            target_paths: tuple[str, ...] = ()
            if definition is not None and hasattr(definition, "extract_target_paths"):
                target_paths = definition.extract_target_paths(arguments if isinstance(arguments, dict) else {})

            eval_ctx = PolicyEvaluationContext(
                session_id=self.active_session_id,
                active_mode=self.active_mode,
                workspace_root=self.policy.workspace_root,
                action_name=name,
                arguments=arguments if isinstance(arguments, dict) else {},
                is_planned_step=is_planned_step,
                intent_id=intent_id,
                plan_id=plan_id,
                plan_revision=plan_revision,
                authorized_scope=authorized_scope,
                target_paths=target_paths,
            )
            decision = self.policy_engine.evaluate(eval_ctx)


            if decision.verdict == PolicyVerdict.DENY:
                self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"denied by PolicyEngine: {decision.reason}", False)
                err_msg = f"Action '{name}' denied by PolicyEngine in mode '{self.active_mode}': {decision.reason}"
                if return_observation:
                    from ada.runtime.action import RuntimeObservation
                    return RuntimeObservation(
                        action_id=act_id,
                        tool_name=name,
                        success=False,
                        output="",
                        error=err_msg,
                        error_type="PermissionError",
                    )
                raise PermissionError(err_msg)

            needs_explicit_approval = (
                decision.verdict == PolicyVerdict.ASK_APPROVAL
                or (
                    decision.verdict == PolicyVerdict.ALLOW
                    and definition is not None
                    and definition.approval == ToolApprovalRequirement.ALWAYS
                    and not getattr(self.policy, "auto_approve", False)
                )
            )
            if needs_explicit_approval:
                approved_by_host = self.approvals.request(
                    name,
                    arguments if isinstance(arguments, dict) else {},
                    session_id=self.active_session_id,
                )
                if not approved_by_host:
                    self.audit.record(name, arguments if isinstance(arguments, dict) else {}, "denied: user approval rejected", False)
                    err_msg = f"User rejected approval for '{name}' in mode '{self.active_mode}'"
                    if return_observation:
                        from ada.runtime.action import RuntimeObservation
                        return RuntimeObservation(
                            action_id=act_id,
                            tool_name=name,
                            success=False,
                            output="",
                            error=err_msg,
                            error_type="PermissionError",
                        )
                    raise PermissionError(err_msg)

        # If definition is None, tool only existed as a mock for PolicyEngine test fixture
        if definition is None:
            err = UnknownToolError(f"Tool '{name}' has no registered implementation in ToolRegistry.")
            if return_observation:
                from ada.runtime.action import RuntimeObservation
                return RuntimeObservation(
                    action_id=act_id,
                    tool_name=name,
                    success=False,
                    output="",
                    error=str(err),
                    error_type="UnknownToolError",
                )
            raise err

        # 5. Legacy Static-Policy and Approval Fallback (strictly when policy_engine is None)
        approved = True
        if not self.policy_engine:
            legacy_cap = _resolve_legacy_capability(definition)
            if legacy_cap and not self.policy.allows(legacy_cap):
                self.audit.record(name, arguments if isinstance(arguments, dict) else {}, "denied: capability", False)
                err_msg = f"Capability denied: {legacy_cap}"
                if return_observation:
                    from ada.runtime.action import RuntimeObservation
                    return RuntimeObservation(
                        action_id=act_id,
                        tool_name=name,
                        success=False,
                        output="",
                        error=err_msg,
                        error_type="PermissionError",
                    )
                raise PermissionError(err_msg)

            needs_policy_appr = self.policy.needs_approval(legacy_cap) if legacy_cap else False
            needs_tool_appr = (definition.approval == ToolApprovalRequirement.ALWAYS)
            approved = not (needs_policy_appr or needs_tool_appr) or self.approvals.request(
                name,
                arguments if isinstance(arguments, dict) else {},
                session_id=self.active_session_id,
            )
            if not approved:
                self.audit.record(name, arguments if isinstance(arguments, dict) else {}, "denied: approval", False)
                err_msg = f"Approval required for tool: {name}"
                if return_observation:
                    from ada.runtime.action import RuntimeObservation
                    return RuntimeObservation(
                        action_id=act_id,
                        tool_name=name,
                        success=False,
                        output="",
                        error=err_msg,
                        error_type="PermissionError",
                    )
                raise PermissionError(err_msg)

        # 6. Canonical Mutation Detection & Checkpoint Pre-Mutation
        is_mutating = definition.is_mutating
        target_path_str = None
        if self.checkpoint_manager and is_mutating:
            target_path_str = arguments.get("path") or arguments.get("file_path") or arguments.get("target")
            if target_path_str:
                snap_res = self.checkpoint_manager.prepare_mutation(path=str(target_path_str))
                if not snap_res.success:
                    self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"denied: checkpoint {snap_res.error}", False)
                    err_msg = f"Checkpoint prepare_mutation failed for path '{target_path_str}': {snap_res.error}"
                    if return_observation:
                        from ada.runtime.action import RuntimeObservation
                        return RuntimeObservation(
                            action_id=act_id,
                            tool_name=name,
                            success=False,
                            output="",
                            error=err_msg,
                            error_type="PermissionError",
                        )
                    raise PermissionError(err_msg)

        # 7. Canonical Handler Resolution & Approved Execution Request Handoff
        try:
            handler = self.registry.get_handler(name) if self.registry.has(name) else None
            from ada.runtime.action import AgentAction, ApprovedExecutionRequest, RuntimeObservation
            from ada.runtime.process import LocalRuntime

            action = AgentAction.create(tool_name=name, arguments=arguments, action_id=act_id)
            req = ApprovedExecutionRequest(
                action=action,
                definition=definition,
                handler=handler,
                arguments=arguments,
            )

            # 7.1 Validate Governed / Planned Execution Prerequisite Contracts Fail-Closed
            is_governed = is_planned_step or bool(plan_id) or (authorized_scope is not None)
            target_session_id = session_id or self.active_session_id
            store = session_store or self.session_store

            if is_governed:
                clean_step_id = str(step_id or "").strip()
                if not clean_step_id or clean_step_id == "unspecified_step":
                    self.audit.record(name, arguments if isinstance(arguments, dict) else {}, "denied: missing step_id for governed execution", False)
                    err_msg = "Governed/planned execution requires a valid non-empty step_id"
                    if return_observation:
                        return RuntimeObservation(
                            action_id=act_id,
                            tool_name=name,
                            success=False,
                            output="",
                            error=err_msg,
                            error_type="ValidationError",
                            metadata={"execution_id": exec_id},
                        )
                    raise ValueError(err_msg)

                if not store or not target_session_id:
                    self.audit.record(name, arguments if isinstance(arguments, dict) else {}, "denied: missing session persistence context for governed execution", False)
                    err_msg = "Governed/planned execution requires active session_store and session_id"
                    if return_observation:
                        return RuntimeObservation(
                            action_id=act_id,
                            tool_name=name,
                            success=False,
                            output="",
                            error=err_msg,
                            error_type="PersistenceError",
                            metadata={"execution_id": exec_id},
                        )
                    raise RuntimeError(err_msg)

            # 7.2 Persist ExecutionAttempt Fail-Closed before LocalRuntime execution
            if store and target_session_id:
                from ada.core.models import ExecutionAttempt
                effective_step_id = str(step_id or "unspecified_step")
                effective_step_attempt = int(step_attempt or 1)
                attempt = ExecutionAttempt(
                    execution_id=exec_id,
                    session_id=target_session_id,
                    intent_id=intent_id,
                    plan_id=plan_id,
                    plan_revision=plan_revision,
                    step_id=effective_step_id,
                    step_attempt=effective_step_attempt,
                    action_id=act_id,
                    approved_request_id=action.action_id,
                    status="AUTHORIZED",
                )
                try:
                    store.save_execution_attempt(attempt)
                except Exception as store_err:
                    self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"denied: persistence failure {store_err}", False)
                    err_msg = f"ExecutionAttempt persistence failed in session_store: {store_err}"
                    if return_observation:
                        return RuntimeObservation(
                            action_id=act_id,
                            tool_name=name,
                            success=False,
                            output="",
                            error=err_msg,
                            error_type="PersistenceError",
                            metadata={"execution_id": exec_id},
                        )
                    raise RuntimeError(err_msg)

            exec_runtime = runtime or self.runtime or LocalRuntime()
            if hasattr(exec_runtime, "execute_approved"):
                obs = exec_runtime.execute_approved(req, cancellation_signal=cancellation_signal)
            elif callable(handler):
                import inspect
                sig_params = inspect.signature(handler).parameters if hasattr(handler, "__code__") else {}
                if "cancellation_signal" in sig_params:
                    res_val = handler(**arguments, cancellation_signal=cancellation_signal)
                else:
                    res_val = handler(**arguments)
                obs = RuntimeObservation(
                    action_id=act_id,
                    tool_name=name,
                    success=True,
                    output=str(res_val),
                    metadata={"_raw_result": res_val},
                )
            else:
                raise RuntimeError(f"Tool {name} has no executable handler")

            if obs and hasattr(obs, "metadata") and isinstance(obs.metadata, dict):
                obs.metadata["execution_id"] = exec_id

            if store and target_session_id and hasattr(store, "update_execution_attempt_status"):
                try:
                    store.update_execution_attempt_status(exec_id, "COMPLETED" if obs.success else "FAILED")
                except Exception:
                    pass

            if return_observation:
                # Post-mutation record & Audit
                if self.checkpoint_manager and is_mutating and target_path_str and obs.success:
                    from ada.checkpoint.models import FileOperation
                    is_delete = (ToolEffect.WORKSPACE_DELETE in definition.effects) or (name in ("delete_file", "unlink"))
                    op = FileOperation.DELETED if is_delete else FileOperation.MODIFIED
                    self.checkpoint_manager.record_post_mutation(path=str(target_path_str), operation=op)

                audit_status = "success" if obs.success else f"error: {obs.error}"
                self.audit.record(name, arguments if isinstance(arguments, dict) else {}, audit_status, approved, obs.metadata)
                return obs

            if not obs.success:
                if obs.error_type == "TimeoutError":
                    raise TimeoutError(obs.error)
                elif obs.error_type == "CancellationError":
                    raise RuntimeError(obs.error or "Action execution was cancelled")
                elif obs.error_type == "PermissionError":
                    raise PermissionError(obs.error)
                elif obs.error_type == "UnknownToolError":
                    raise UnknownToolError(obs.error)
                else:
                    raise RuntimeError(obs.error or "Execution failed")

            result = obs.metadata.get("_raw_result", obs.metadata.get("raw_result", obs.output))

        except Exception as error:
            if return_observation and not isinstance(error, (TimeoutError, RuntimeError, PermissionError, UnknownToolError)):
                from ada.runtime.action import RuntimeObservation
                obs = RuntimeObservation(
                    action_id=act_id,
                    tool_name=name,
                    success=False,
                    output="",
                    error=str(error),
                    error_type=type(error).__name__,
                )
                self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"error: {error}", approved)
                return obs
            metadata = error.audit_metadata() if hasattr(error, "audit_metadata") else None
            self.audit.record(name, arguments if isinstance(arguments, dict) else {}, f"error: {error}", approved, metadata)
            raise

        # 8. Post-Mutation Checkpoint Record (for non-return_observation flow)
        if self.checkpoint_manager and is_mutating and target_path_str:
            from ada.checkpoint.models import FileOperation
            is_delete = (ToolEffect.WORKSPACE_DELETE in definition.effects) or (name in ("delete_file", "unlink"))
            op = FileOperation.DELETED if is_delete else FileOperation.MODIFIED
            self.checkpoint_manager.record_post_mutation(path=str(target_path_str), operation=op)

        # 9. Success Audit and Return (for non-return_observation flow)
        metadata = result.audit_metadata() if hasattr(result, "audit_metadata") else None
        self.audit.record(name, arguments if isinstance(arguments, dict) else {}, "success", approved, metadata)
        return result
