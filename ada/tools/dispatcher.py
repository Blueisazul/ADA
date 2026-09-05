from typing import Any

from ada.security.permissions import Policy
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.registry import ToolRegistry
from ada.tools.validation import ToolInputError, validate_input


class ToolDispatcher:
    def __init__(self, registry: ToolRegistry, policy: Policy, approvals: ApprovalManager, audit: AuditLog) -> None:
        self.registry = registry
        self.policy = policy
        self.approvals = approvals
        self.audit = audit

    def definitions(self) -> list[dict[str, object]]:
        return self.registry.definitions()

    def dispatch(self, name: str, arguments: dict[str, Any]) -> Any:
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
        if not self.policy.allows(tool.capability):
            self.audit.record(name, arguments, "denied: capability", False)
            raise PermissionError(f"Capability denied: {tool.capability}")
        needs_tool_approval = tool.requires_approval(arguments) if tool.requires_approval else False
        approved = not (self.policy.needs_approval(tool.capability) or needs_tool_approval) or self.approvals.request(name, arguments)
        if not approved:
            self.audit.record(name, arguments, "denied: approval", False)
            raise PermissionError(f"Approval required for tool: {name}")
        try:
            result = tool.executor(**arguments)
        except Exception as error:
            metadata = error.audit_metadata() if hasattr(error, "audit_metadata") else None
            self.audit.record(name, arguments, f"error: {error}", approved, metadata)
            raise
        metadata = result.audit_metadata() if hasattr(result, "audit_metadata") else None
        self.audit.record(name, arguments, "success", approved, metadata)
        return result
