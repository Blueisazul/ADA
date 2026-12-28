from collections.abc import Callable
import hashlib
import json
from pathlib import Path
from typing import Any, Optional

from ada.agent.compaction import compact_messages
from ada.agent.context import build_system_prompt, mark_untrusted_result
from ada.agent.events import AgentEvent, AgentTermination
from ada.agent.state import AgentState
from ada.agent.verification import Verification
from ada.models.base import ModelProvider, StreamChunk, stream_completion
from ada.runtime import AgentAction, LocalRuntime, RuntimeObservation, RuntimeProtocol
from ada.tools.dispatcher import ToolDispatcher


class AgentLoop:
    """
    ADA 0.4 Agent Reasoning & Iteration Engine.
    Decoupled from physical execution: Agent decides AgentActions, delegates execution
    strictly to RuntimeProtocol, and interprets RuntimeObservations.
    """

    def __init__(
        self,
        model: ModelProvider,
        dispatcher: Optional[ToolDispatcher] = None,
        workspace: str = "",
        max_iterations: int = 12,
        max_errors: int = 3,
        on_event: Optional[Callable[[AgentEvent], None]] = None,
        max_repeated_tool_calls: int = 3,
        verification: Optional[Verification] = None,
        max_context_messages: int = 40,
        max_context_chars: int = 100_000,
        max_tool_result_chars: int = 20_000,
        runtime: Optional[RuntimeProtocol] = None,
        event_stream: Optional[Any] = None,
    ) -> None:
        self.model = model
        self.workspace = workspace
        self.max_iterations = max_iterations
        self.max_errors = max_errors
        self.event_stream = event_stream
        if on_event:
            if not self.event_stream:
                from ada.events.stream import EventStream
                self.event_stream = EventStream()
            def _loop_legacy_adapter(evt: Any) -> None:
                agent_evt = AgentEvent.make(
                    evt.type.value,
                    str(evt.payload.get("message", evt.type.value)),
                    dict(evt.payload),
                )
                on_event(agent_evt)
            self.event_stream.subscribe(_loop_legacy_adapter)
        self.max_repeated_tool_calls = max_repeated_tool_calls
        self.verification = verification
        self.max_context_messages = max_context_messages
        self.max_context_chars = max_context_chars
        self.max_tool_result_chars = max_tool_result_chars
        self._active_state: Optional[AgentState] = None

        # UNIFIED CONTROL & EXECUTION PLANE INITIALIZATION:
        if dispatcher is not None:
            self._dispatcher = dispatcher
            if hasattr(dispatcher, "runtime") and dispatcher.runtime is not None:
                self._runtime: RuntimeProtocol = dispatcher.runtime
            else:
                self._runtime = LocalRuntime(dispatcher=dispatcher)
                dispatcher.runtime = self._runtime
        elif runtime is not None:
            self._runtime = runtime
            if hasattr(runtime, "dispatcher") and getattr(runtime, "dispatcher") is not None:
                self._dispatcher = getattr(runtime, "dispatcher")
            else:
                from ada.tools.registry import ToolRegistry
                from ada.security.permissions import Policy
                from ada.tools.approvals import ApprovalManager
                from ada.tools.audit import AuditLog
                ws_path = Path(self.workspace) if self.workspace else Path.cwd()
                self._dispatcher = ToolDispatcher(
                    registry=ToolRegistry(),
                    policy=Policy(workspace_root=ws_path),
                    approvals=ApprovalManager(),
                    audit=AuditLog(ws_path / "audit.jsonl"),
                    runtime=runtime,
                )
        else:
            raise ValueError("AgentLoop requires either a runtime or a dispatcher instance")

    @property
    def runtime(self) -> RuntimeProtocol:
        """Returns the execution runtime boundary."""
        return self._runtime

    @property
    def dispatcher(self) -> Any:
        """Returns the governing ToolDispatcher instance."""
        return self._dispatcher

    def run(
        self,
        user_message: str,
        state: Optional[AgentState] = None,
        project_context: str = "",
        *,
        authorized_scope: Optional[Any] = None,
        is_planned_step: bool = False,
        intent_id: str = "",
        plan_id: str = "",
        plan_revision: int = 0,
        step_id: str = "",
        step_attempt: int = 1,
        session_id: str = "",
        session_store: Optional[Any] = None,
        allowed_tools: Optional[list[str] | tuple[str, ...] | set[str]] = None,
    ) -> str:
        state = state or AgentState()
        self._active_state = state
        eff_session_id = session_id or getattr(state, "session_id", "") or ""
        if eff_session_id and not getattr(state, "session_id", ""):
            state.session_id = eff_session_id
        if not state.messages:
            state.messages.append({"role": "system", "content": build_system_prompt(Path(self.workspace), project_context=project_context)})
        state.messages.append({"role": "user", "content": user_message})
        state.tool_call_signatures.clear()
        allowed_tools_set = {str(t).strip().lower() for t in allowed_tools if str(t).strip()} if allowed_tools else None
        turn_iterations = 0
        turn_errors = 0
        while turn_iterations < self.max_iterations:
            if state.cancelled:
                return self._terminate(state, "cancelled", True, "Execution was cancelled")
            turn_iterations += 1
            state.iterations += 1
            if turn_iterations == 1:
                self._emit("turn_start", f"Iteración {turn_iterations}", {"iteration": turn_iterations})
            self._emit("model_request", f"Iteración {turn_iterations}", {"iteration": turn_iterations})
            tool_defs = self._runtime.definitions()
            if allowed_tools_set is not None:
                tool_defs = [
                    td for td in tool_defs
                    if str((td.get("function") or {}).get("name", td.get("name", ""))).strip().lower() in allowed_tools_set
                ]
            try:
                compacted = compact_messages(
                    state.messages,
                    self.max_context_messages,
                    self.max_context_chars,
                    self.max_tool_result_chars,
                )
                def _on_stream_chunk(chunk: StreamChunk) -> None:
                    if chunk.text_delta or chunk.reasoning_delta:
                        self._emit(
                            "token_delta",
                            chunk.text_delta or "",
                            {
                                "delta": chunk.text_delta,
                                "reasoning_delta": chunk.reasoning_delta,
                                "iteration": turn_iterations,
                            },
                        )

                response = stream_completion(
                    self.model,
                    compacted,
                    tools=tool_defs,
                    on_chunk=_on_stream_chunk if self.event_stream is not None else None,
                    should_cancel=lambda: bool(state.cancelled),
                )
            except Exception as error:
                state.consecutive_errors += 1
                turn_errors += 1
                self._emit("error", str(error), {"recoverable": turn_errors < self.max_errors})
                if turn_errors >= self.max_errors:
                    return self._terminate(state, "model_error_limit", False, str(error), turn_errors)
                continue
            if state.cancelled:
                return self._terminate(state, "cancelled", True, "Execution was cancelled")
            state.consecutive_errors = 0
            self._emit("model_response", "Model response received", {"tool_calls": len(response.tool_calls), "finish_reason": response.finish_reason})
            if not response.tool_calls:
                state.messages.append({"role": "assistant", "content": response.text})
                if self.verification and self.verification.required:
                    verification = self.verification.verify()
                    state.verification_evidence.extend(verification.evidence)
                    self._emit("verification_result", verification.reason, {"verified": verification.verified, "evidence": verification.evidence})
                    if not verification.verified:
                        return self._terminate(state, "verification_failed", False, verification.reason, turn_errors)
                self._emit("completed", response.text, {"verified": not self.verification or not self.verification.required or verification.verified})
                state.termination = AgentTermination("completed", True, state.iterations, turn_errors, "Final model response received")
                return response.text
            state.messages.append({
                "role": "assistant",
                "content": response.text or None,
                "tool_calls": [
                    {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": _json_arguments(call.arguments)}}
                    for call in response.tool_calls
                ],
            })
            for call in response.tool_calls:
                signature = _tool_call_signature(call.name, call.arguments)
                count = state.tool_call_signatures.get(signature, 0) + 1
                state.tool_call_signatures[signature] = count
                self._emit("tool_requested", call.name, {"arguments": call.arguments, "repeat_count": count})
                if count > self.max_repeated_tool_calls:
                    return self._terminate(state, "repeated_tool_call", False, f"Repeated identical call to {call.name}", turn_errors)

                # --- AGENTLOOP -> TOOLDISPATCHER -> APPROVEDEXECUTIONREQUEST -> EXECUTIONRUNTIME ---
                action = AgentAction.create(tool_name=call.name, arguments=call.arguments, action_id=call.id)
                self._emit("tool_start", call.name, {"arguments": call.arguments})

                canc_sig = getattr(state, "cancellation_signal", None) or getattr(self, "cancellation_signal", None)
                dispatch_kwargs: dict[str, Any] = {
                    "cancellation_signal": canc_sig,
                    "return_observation": True,
                    "action_id": call.id,
                }
                if is_planned_step or authorized_scope is not None or plan_id:
                    dispatch_kwargs.update({
                        "authorized_scope": authorized_scope,
                        "is_planned_step": is_planned_step,
                        "intent_id": intent_id,
                        "plan_id": plan_id,
                        "plan_revision": plan_revision,
                        "step_id": step_id,
                        "step_attempt": step_attempt,
                    })
                if eff_session_id:
                    dispatch_kwargs["session_id"] = eff_session_id
                if session_store is not None:
                    dispatch_kwargs["session_store"] = session_store

                observation: RuntimeObservation = self.dispatcher.dispatch(
                    call.name,
                    call.arguments,
                    **dispatch_kwargs,
                )
                if not getattr(observation, "action_id", None) or observation.action_id.startswith(("blocked_", "unknown_", "invalid_", "denied_", "rejected_", "checkpoint_fail_", "err_")):
                    observation.action_id = call.id

                if observation.success:
                    result = observation.output
                    if self.verification:
                        self.verification.record(call.name, result)
                    state.record_evidence({"tool": call.name, "success": True})
                    result_text = mark_untrusted_result(f"TOOL {call.name}", result)
                    state.messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": result_text})
                    self._emit("tool_executed", call.name, {"result": str(result)[:1000]})
                    self._emit("tool_result", call.name, {"result": str(result)[:1000]})
                else:
                    state.consecutive_errors += 1
                    turn_errors += 1
                    err_msg = observation.error or "Unknown tool execution error"
                    err_type = observation.error_type or "Error"
                    if err_type in ("KeyError", "UnknownToolError"):
                        formatted_error = f"TOOL ERROR: Tool '{call.name}' is not registered in ToolRegistry. Please call only registered tools provided in the tool definitions (such as list_files, read_files, apply_patch, run_tests, search, git)."
                    else:
                        formatted_error = f"TOOL ERROR executing '{call.name}': {err_msg}"
                    state.record_evidence({"tool": call.name, "success": False, "error": err_msg})
                    state.messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": mark_untrusted_result(f"TOOL {call.name} ERROR", formatted_error)})
                    self._emit("tool_rejected" if err_type == "PermissionError" else "tool_error", err_msg, {"tool": call.name, "recoverable": turn_errors < self.max_errors})
                    if turn_errors >= self.max_errors:
                        return self._terminate(state, "tool_error_limit", False, err_msg, turn_errors)
        return self._terminate(state, "iteration_limit", False, f"Maximum iterations reached: {self.max_iterations}", turn_errors)

    def _terminate(self, state: AgentState, reason: str, recoverable: bool, detail: str, errors: int = 0) -> str:
        state.termination = AgentTermination(reason, recoverable, state.iterations, errors, detail)
        self._emit("loop_termination", detail, state.termination.as_dict())
        if reason == "cancelled":
            return "ADA: ejecución cancelada."
        return f"ADA: ejecución detenida ({reason}): {detail}"

    @staticmethod
    def _tool_arguments(arguments: dict[str, Any]) -> str:
        return _json_arguments(arguments)

    def _emit(self, event_type: str, message: str, data: dict[str, Any] | None = None) -> None:
        event = AgentEvent.make(event_type, message, data)
        sid = self._active_state.session_id if hasattr(self, "_active_state") and self._active_state and hasattr(self._active_state, "session_id") else ""
        if hasattr(self, "_active_state") and self._active_state is not None:
            self._active_state.events.append(event)
        disp = self.dispatcher
        audit = getattr(disp, "audit", None)
        if audit is not None and hasattr(audit, "record_event"):
            audit.record_event(event_type, message, data)

        if hasattr(self, "event_stream") and self.event_stream is not None:
            from ada.events.models import Event
            ev_type = _map_to_event_type(event_type)
            if ev_type is not None:
                payload = {"message": message}
                if data:
                    payload.update(data)
                self.event_stream.publish(Event.create(session_id=sid, event_type=ev_type, payload=payload))


def _json_arguments(arguments: dict[str, Any]) -> str:
    return json.dumps(arguments, ensure_ascii=True, separators=(",", ":"))


def _tool_call_signature(name: str, arguments: dict[str, Any]) -> str:
    payload = json.dumps({"name": name, "arguments": arguments}, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _map_to_event_type(event_type: str) -> Optional[Any]:
    from ada.events.types import EventType
    if event_type == "token_delta":
        return EventType.TOKEN_DELTA
    elif event_type == "tool_start":
        return EventType.TOOL_CALL
    elif event_type == "tool_result":
        return EventType.TOOL_RESULT
    elif event_type in ("tool_error", "tool_rejected"):
        return EventType.TOOL_ERROR
    elif event_type in ("error", "loop_termination"):
        return EventType.ERROR
    return None
