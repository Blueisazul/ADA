from collections.abc import Callable
import hashlib
import json
from typing import Any

from ada.agent.compaction import compact_messages
from ada.agent.context import build_system_prompt, mark_untrusted_result
from ada.agent.events import AgentEvent, AgentTermination
from ada.agent.state import AgentState
from ada.agent.verification import Verification
from ada.models.base import ModelProvider
from ada.tools.dispatcher import ToolDispatcher


class AgentLoop:
    def __init__(self, model: ModelProvider, dispatcher: ToolDispatcher, workspace: str, max_iterations: int = 12, max_errors: int = 3, on_event: Callable[[AgentEvent], None] | None = None, max_repeated_tool_calls: int = 3, verification: Verification | None = None, max_context_messages: int = 40, max_context_chars: int = 100_000, max_tool_result_chars: int = 20_000) -> None:
        self.model = model
        self.dispatcher = dispatcher
        self.workspace = workspace
        self.max_iterations = max_iterations
        self.max_errors = max_errors
        self.on_event = on_event
        self.max_repeated_tool_calls = max_repeated_tool_calls
        self.verification = verification
        self.max_context_messages = max_context_messages
        self.max_context_chars = max_context_chars
        self.max_tool_result_chars = max_tool_result_chars
        self._active_state: AgentState | None = None

    def run(self, user_message: str, state: AgentState | None = None) -> str:
        state = state or AgentState()
        self._active_state = state
        if not state.messages:
            state.messages.append({"role": "system", "content": build_system_prompt(self.workspace)})
        state.messages.append({"role": "user", "content": user_message})
        state.tool_call_signatures.clear()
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
            try:
                response = self.model.complete(compact_messages(state.messages, self.max_context_messages, self.max_context_chars, self.max_tool_result_chars), self.dispatcher.definitions())
            except Exception as error:
                state.consecutive_errors += 1
                turn_errors += 1
                self._emit("error", str(error), {"recoverable": turn_errors < self.max_errors})
                if turn_errors >= self.max_errors:
                    return self._terminate(state, "model_error_limit", False, str(error), turn_errors)
                continue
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
                try:
                    self._emit("tool_start", call.name, {"arguments": call.arguments})
                    result = self.dispatcher.dispatch(call.name, call.arguments)
                    if self.verification:
                        self.verification.record(call.name, result)
                    state.record_evidence({"tool": call.name, "success": True})
                    result_text = mark_untrusted_result(f"TOOL {call.name}", result)
                    state.messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": result_text})
                    self._emit("tool_executed", call.name, {"result": str(result)[:1000]})
                    self._emit("tool_result", call.name, {"result": str(result)[:1000]})
                except Exception as error:
                    state.consecutive_errors += 1
                    turn_errors += 1
                    if isinstance(error, KeyError):
                        formatted_error = f"TOOL ERROR: Tool '{call.name}' is not registered in ToolRegistry. Please call only registered tools provided in the tool definitions (such as list_files, read_files, apply_patch, run_tests, search, git)."
                    else:
                        formatted_error = f"TOOL ERROR executing '{call.name}': {error}"
                    state.record_evidence({"tool": call.name, "success": False, "error": str(error)})
                    state.messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": mark_untrusted_result(f"TOOL {call.name} ERROR", formatted_error)})
                    self._emit("tool_rejected" if isinstance(error, PermissionError) else "tool_error", str(error), {"tool": call.name, "recoverable": turn_errors < self.max_errors})
                    if turn_errors >= self.max_errors:
                        return self._terminate(state, "tool_error_limit", False, str(error), turn_errors)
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
        # Keep a local event trail for reconstruction without storing secrets in a separate channel.
        # Tool payloads remain bounded by the event consumers and tool audit redaction.
        if hasattr(self, "_active_state") and self._active_state is not None:
            self._active_state.events.append(event)
        audit = getattr(self.dispatcher, "audit", None)
        if audit is not None and hasattr(audit, "record_event"):
            audit.record_event(event_type, message, data)
        if self.on_event:
            self.on_event(event)


def _json_arguments(arguments: dict[str, Any]) -> str:
    return json.dumps(arguments, ensure_ascii=True, separators=(",", ":"))


def _tool_call_signature(name: str, arguments: dict[str, Any]) -> str:
    payload = json.dumps({"name": name, "arguments": arguments}, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
