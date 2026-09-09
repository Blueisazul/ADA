"""
ADA 0.4 Core Execution Router.
Encapsulates routing decisions (direct AgentLoop vs PlanDrivenOrchestrator)
away from HostController and presentation layers.
"""

from typing import Any, Callable, Optional, Tuple
from ada.agent.events import AgentEvent
from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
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
    ) -> None:
        self.loop = loop
        self.orchestrator = orchestrator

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
        needs_planning = should_plan(prompt)
        mode_used = "planned_orchestration" if needs_planning else "direct_agent"

        event_stream = getattr(self.loop, "event_stream", None) or getattr(self.orchestrator, "event_stream", None)
        if event_stream:
            from ada.events import Event, EventType
            event_stream.publish(
                Event.create(
                    session_id=state.session_id if state else "",
                    event_type=EventType.ROUTING_DECISION,
                    payload={"mode": mode_used, "planned": needs_planning},
                )
            )

        if needs_planning:
            mode_used = "planned_orchestration"
            try:
                result = self.orchestrator.run_planned_task(prompt, state=state)
                output_text = format_orchestrator_result(result) if hasattr(result, "success") else str(result)
                success = getattr(result, "success", True)
                status = "completed" if success else "verification_failed"
                return mode_used, output_text, success, status
            except Exception as ex:
                return mode_used, f"Error in orchestration: {ex}", False, "error"
        else:
            mode_used = "direct_agent"
            try:
                output_text = self.loop.run(prompt, state=state)
                term = getattr(state, "termination", None)
                if term and getattr(term, "reason", "") == "cancelled":
                    return mode_used, output_text, False, "cancelled"
                elif term and getattr(term, "reason", "") not in ("", "completed"):
                    return mode_used, output_text, False, getattr(term, "reason", "error")
                return mode_used, output_text, True, "completed"
            except Exception as ex:
                return mode_used, f"Error in AgentLoop: {ex}", False, "error"
