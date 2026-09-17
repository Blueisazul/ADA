"""
ADA 0.4 LocalRuntime Execution Engine.
Wraps ToolDispatcher to safely execute AgentActions, capture timing telemetry,
catch execution errors, and return structured RuntimeObservations.
Isolates execution from model completion, reasoning, prompts, and UI components.
"""

import time
from typing import Any, Dict, List, Optional
from ada.runtime.action import AgentAction, RuntimeObservation
from ada.runtime.protocol import RuntimeProtocol
from ada.tools.dispatcher import ToolDispatcher


class LocalRuntime(RuntimeProtocol):
    """
    Concrete Local Runtime execution boundary.
    Executes AgentActions via ToolDispatcher and returns RuntimeObservations.
    Does NOT depend on ModelProvider, Prompts, Planners, or CLI UI components.
    """

    def __init__(self, dispatcher: ToolDispatcher) -> None:
        if not hasattr(dispatcher, "dispatch") or not callable(getattr(dispatcher, "dispatch")):
            raise TypeError("LocalRuntime requires a valid ToolDispatcher instance")
        self.dispatcher: ToolDispatcher = dispatcher

    def definitions(self) -> List[Dict[str, Any]]:
        """Returns tool definitions from dispatcher registry."""
        return self.dispatcher.definitions()

    def execute_action(self, action: AgentAction) -> RuntimeObservation:
        """Executes an AgentAction and produces a RuntimeObservation."""
        start_time = time.monotonic()
        from ada.security.sanitizer import sanitize_output

        try:
            result = self.dispatcher.dispatch(action.tool_name, action.arguments)
            duration_ms = (time.monotonic() - start_time) * 1000.0
            output_str = str(result) if result is not None else ""
            clean_output, redacted = sanitize_output(output_str)
            meta = result.audit_metadata() if hasattr(result, "audit_metadata") and callable(result.audit_metadata) else {}
            final_meta = dict(meta) if isinstance(meta, dict) else {}
            if redacted:
                final_meta["output_sanitized"] = True
            return RuntimeObservation(
                action_id=action.action_id,
                tool_name=action.tool_name,
                success=True,
                output=clean_output,
                duration_ms=duration_ms,
                metadata=final_meta,
            )
        except Exception as error:
            duration_ms = (time.monotonic() - start_time) * 1000.0
            error_type = type(error).__name__
            err_msg = str(error)
            clean_err, _ = sanitize_output(err_msg)
            meta = error.audit_metadata() if hasattr(error, "audit_metadata") and callable(error.audit_metadata) else {}
            return RuntimeObservation(
                action_id=action.action_id,
                tool_name=action.tool_name,
                success=False,
                output="",
                error=clean_err,
                error_type=error_type,
                duration_ms=duration_ms,
                metadata=meta if isinstance(meta, dict) else {},
            )
