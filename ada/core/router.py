"""
ADA 0.4 Core Execution Router.
Encapsulates routing decisions (direct AgentLoop vs PlanDrivenOrchestrator)
away from HostController and presentation layers.
"""

from pathlib import Path
from typing import Any, Callable, Optional, Tuple
from ada.agent.events import AgentEvent
from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
from ada.context import ContextEngine, ContextQuery
from ada.orchestrator import PlanDrivenOrchestrator, format_orchestrator_result
from ada.planning.policy import should_plan


class ExecutionRouter:
    """
    Core execution router. Determines whether a prompt routes to
    direct AgentLoop or PlanDrivenOrchestrator, executes the task,
    and returns a structured outcome tuple.
    """

    def __init__(
        self,
        loop: AgentLoop,
        orchestrator: PlanDrivenOrchestrator,
        context_engine: Optional[ContextEngine] = None,
    ) -> None:
        self.loop = loop
        self.orchestrator = orchestrator
        self.context_engine = context_engine or ContextEngine()

    def route_and_execute(
        self,
        prompt: str,
        state: AgentState,
        on_event: Optional[Callable[[AgentEvent], None]] = None,
    ) -> Tuple[str, str, bool, str]:
        """
        Routes prompt to AgentLoop or PlanDrivenOrchestrator based on core policy.
        Returns: (mode_used, output_text, success, status_string)
        """
        active_mode = getattr(state, "active_mode", "CODE") if state else "CODE"
        from ada.planning.policy import extract_execution_intent
        execution_intent = extract_execution_intent(prompt, active_mode=active_mode)

        needs_planning = should_plan(prompt)
        mode_used = "planned_orchestration" if needs_planning else "direct_agent"

        # Pre-condition context using ContextEngine
        ws_path = Path(getattr(self.loop, "workspace", "") or ".").resolve()
        active_files = state.get_active_files() if (state and hasattr(state, "get_active_files")) else []
        query = ContextQuery(
            query=prompt,
            workspace_root=ws_path,
            active_files=active_files,
            max_tokens=2048 if needs_planning else 1024,
            mode="orchestrated" if needs_planning else "direct",
        )
        compact_ctx = self.context_engine.build_context(query)

        event_stream = getattr(self.loop, "event_stream", None) or getattr(self.orchestrator, "event_stream", None)
        if event_stream:
            from ada.events import Event, EventType
            event_stream.publish(
                Event.create(
                    session_id=state.session_id if state else "",
                    event_type=EventType.ROUTING_DECISION,
                    payload={"mode": mode_used, "planned": needs_planning, "intent": execution_intent.to_dict()},
                )
            )

        if needs_planning:
            mode_used = "planned_orchestration"
            try:
                result = self.orchestrator.run_planned_task(
                    prompt,
                    state=state,
                    extra_context=compact_ctx.repo_map_text,
                    execution_intent=execution_intent,
                )
                output_text = format_orchestrator_result(result) if hasattr(result, "success") else str(result)
                success = getattr(result, "success", True)
                plan_status = getattr(result, "status", None)
                plan_status_val = plan_status.value if hasattr(plan_status, "value") else str(plan_status or "")
                if success:
                    status = "completed"
                elif plan_status_val == "CANCELLED":
                    status = "cancelled"
                elif plan_status_val == "BLOCKED":
                    status = "blocked"
                else:
                    status = "verification_failed"
                return mode_used, output_text, success, status
            except Exception as ex:
                return mode_used, f"Error in orchestration: {ex}", False, "error"
        else:
            mode_used = "direct_agent"
            try:
                output_text = self.loop.run(prompt, state=state, project_context=compact_ctx.repo_map_text)
                term = getattr(state, "termination", None)
                if term and getattr(term, "reason", "") == "cancelled":
                    return mode_used, output_text, False, "cancelled"
                elif term and getattr(term, "reason", "") not in ("", "completed"):
                    return mode_used, output_text, False, getattr(term, "reason", "error")
                return mode_used, output_text, True, "completed"
            except Exception as ex:
                return mode_used, f"Error in AgentLoop: {ex}", False, "error"
