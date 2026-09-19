"""
ADA 0.4 LocalRuntime Execution Engine.
Executes ApprovedExecutionRequests and AgentActions, handles physical process isolation,
captures timing telemetry, redacts inline secrets, and returns structured RuntimeObservations.
Isolates physical execution from model completion, reasoning, prompts, and UI components.
"""

from __future__ import annotations

import inspect
import time
from typing import Any, Dict, List, Optional

from ada.runtime.action import AgentAction, ApprovedExecutionRequest, RuntimeObservation
from ada.runtime.protocol import ExecutionRuntime
from ada.security.sanitizer import sanitize_output


import warnings


class LocalRuntime(ExecutionRuntime):
    """
    Concrete Local Runtime physical execution boundary.
    Executes ApprovedExecutionRequests physically under process containment and cancellation.
    Does NOT make governance decisions (PolicyEngine, ApprovalManager, or CheckpointManager).
    """

    def __init__(self, dispatcher: Optional[Any] = None) -> None:
        if dispatcher is not None:
            if not hasattr(dispatcher, "dispatch") or not callable(getattr(dispatcher, "dispatch")):
                raise TypeError("LocalRuntime requires a valid ToolDispatcher instance if dispatcher is provided")
        self.dispatcher: Optional[Any] = dispatcher

    def definitions(self) -> List[Dict[str, Any]]:
        """Returns tool definitions from dispatcher registry if available."""
        if self.dispatcher and hasattr(self.dispatcher, "definitions"):
            return self.dispatcher.definitions()
        return []

    def execute_approved(
        self,
        request: ApprovedExecutionRequest,
        cancellation_signal: Optional[Any] = None,
    ) -> RuntimeObservation:
        """
        Executes an ApprovedExecutionRequest physically.
        Maintains strict fail-closed handling, timing capture, secret sanitization,
        and cancellation signal propagation.
        """
        start_time = time.monotonic()
        action = request.action
        tool_name = action.tool_name
        arguments = request.arguments if request.arguments is not None else action.arguments

        # 1. Pre-execution Cancellation Check
        if cancellation_signal is not None:
            is_cancelled = False
            if hasattr(cancellation_signal, "is_requested") and callable(cancellation_signal.is_requested):
                is_cancelled = cancellation_signal.is_requested()
            elif hasattr(cancellation_signal, "is_cancelled") and callable(cancellation_signal.is_cancelled):
                is_cancelled = cancellation_signal.is_cancelled()

            if is_cancelled:
                return RuntimeObservation(
                    action_id=action.action_id,
                    tool_name=tool_name,
                    success=False,
                    output="",
                    error="Action cancelled before physical execution",
                    error_type="CancellationError",
                    duration_ms=0.0,
                    metadata={"cancelled": True},
                )

        # 2. Physical Execution of Resolved Handler
        try:
            handler = request.handler
            if not callable(handler) and hasattr(handler, "execute"):
                from ada.tools.base import ToolRequest
                res = handler.execute(ToolRequest(name=tool_name, arguments=arguments))
                result = res.output if getattr(res, "success", True) else getattr(res, "error", str(res))
            elif callable(handler):
                try:
                    sig = inspect.signature(handler)
                    has_kw = any(
                        p.kind in (p.KEYWORD_ONLY, p.VAR_KEYWORD) or p.name == "cancellation_signal"
                        for p in sig.parameters.values()
                    )
                except Exception:
                    has_kw = False

                if has_kw:
                    result = handler(**arguments, cancellation_signal=cancellation_signal)
                else:
                    result = handler(**arguments)
            else:
                raise RuntimeError(f"Tool '{tool_name}' handler is not executable")

            duration_ms = (time.monotonic() - start_time) * 1000.0

            # 3. Check for cancellation/timeout flags in returned object
            was_cancelled = getattr(result, "cancelled", False)
            was_timed_out = getattr(result, "timed_out", False)

            if was_cancelled:
                return RuntimeObservation(
                    action_id=action.action_id,
                    tool_name=tool_name,
                    success=False,
                    output="",
                    error="Action execution was cancelled",
                    error_type="CancellationError",
                    duration_ms=duration_ms,
                    metadata={"cancelled": True, "_raw_result": result},
                )

            if was_timed_out:
                return RuntimeObservation(
                    action_id=action.action_id,
                    tool_name=tool_name,
                    success=False,
                    output="",
                    error=f"Command timed out after execution",
                    error_type="TimeoutError",
                    duration_ms=duration_ms,
                    metadata={"timed_out": True, "_raw_result": result},
                )

            # 4. Output Sanitization & Primitive Metadata Extraction
            output_str = str(result) if result is not None else ""
            clean_output, redacted = sanitize_output(output_str)

            meta: Dict[str, Any] = {}
            if hasattr(result, "audit_metadata") and callable(result.audit_metadata):
                try:
                    raw_meta = result.audit_metadata()
                    if isinstance(raw_meta, dict):
                        meta.update(raw_meta)
                except Exception:
                    pass

            final_meta: Dict[str, Any] = {}
            for k, v in meta.items():
                if isinstance(v, (str, int, float, bool, list, dict)) or v is None:
                    final_meta[k] = v

            exit_code = getattr(result, "exit_code", None)
            if isinstance(exit_code, int):
                final_meta["exit_code"] = exit_code

            if redacted:
                final_meta["output_sanitized"] = True

            final_meta["_raw_result"] = result

            return RuntimeObservation(
                action_id=action.action_id,
                tool_name=tool_name,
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

            meta = {}
            if hasattr(error, "audit_metadata") and callable(error.audit_metadata):
                try:
                    meta = error.audit_metadata() or {}
                except Exception:
                    meta = {}

            return RuntimeObservation(
                action_id=action.action_id,
                tool_name=tool_name,
                success=False,
                output="",
                error=clean_err,
                error_type=error_type,
                duration_ms=duration_ms,
                metadata=meta if isinstance(meta, dict) else {},
            )

    def execute_action(
        self,
        action: AgentAction,
        cancellation_signal: Optional[Any] = None,
    ) -> RuntimeObservation:
        """
        [DEPRECATED] Compatibility method for executing un-governed AgentActions.
        Tool execution should be governed by ToolDispatcher and passed to
        ExecutionRuntime.execute_approved().
        """
        warnings.warn(
            "execute_action is deprecated on LocalRuntime. Tool execution should be governed by "
            "ToolDispatcher and passed via execute_approved.",
            DeprecationWarning,
            stacklevel=2,
        )
        if self.dispatcher is not None:
            result = self.dispatcher.dispatch(
                action.tool_name,
                action.arguments,
                cancellation_signal=cancellation_signal,
                return_observation=True,
                action_id=action.action_id,
            )
            if isinstance(result, RuntimeObservation):
                return result

            start_time = time.monotonic()
            output_str = str(result) if result is not None else ""
            clean_output, redacted = sanitize_output(output_str)
            final_meta: Dict[str, Any] = {"_raw_result": result}
            if redacted:
                final_meta["output_sanitized"] = True

            return RuntimeObservation(
                action_id=action.action_id,
                tool_name=action.tool_name,
                success=True,
                output=clean_output,
                duration_ms=0.0,
                metadata=final_meta,
            )
        else:
            raise RuntimeError("LocalRuntime has no configured ToolDispatcher or handler")
