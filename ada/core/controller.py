"""
ADA 0.4 Core HostController Boundary & Facade.
Provides a stable, decoupled entry point for any Host (CLI, VS Code, Test Harnesses).
Isolates UI hosts from AgentLoop, PlanDrivenOrchestrator, Planner, Runtime, and SQL persistence details.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
import uuid

from ada.agent.events import AgentEvent
from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
from ada.application import build_orchestrated_application, _DEFAULT_CHECKPOINT
from ada.core.router import ExecutionRouter
from ada.domain.session import SessionState
from ada.events.models import Event
from ada.events.stream import EventStream, SubscriptionHandle
from ada.events.types import EventType
from ada.orchestrator import PlanDrivenOrchestrator
from ada.planning.models import PlanState
from ada.runtime.action import AgentAction
from ada.security.modes import ModeRegistry
from ada.sessions.models import Session
from ada.sessions.sqlite import SQLiteSessionStore


@dataclass(frozen=True)
class HostResult:
    """Stable, decoupled DTO returned by HostController to Hosts."""
    session_id: str
    success: bool
    status: str          # "completed" | "cancelled" | "error" | "verification_failed"
    output: str
    summary: str
    mode_used: str       # "direct_agent" | "planned_orchestration"
    iterations: int = 0
    errors: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


class HostController:
    """
    Core Host Boundary Facade.
    Composes SessionStore, ExecutionRouter, AgentLoop, Orchestrator, LocalRuntime, and EventStream
    without exposing internal Core abstractions to the Host.
    """

    def __init__(
        self,
        workspace_path: Optional[Path] = None,
        approval_callback: Optional[Callable[..., bool]] = None,
        root_path: Optional[Path] = None,
        router: Optional[ExecutionRouter] = None,
        session_store: Optional[SQLiteSessionStore] = None,
        event_stream: Optional[EventStream] = None,
        pending_approval_store: Optional[Any] = None,
        approval_timeout: float = 120.0,
        checkpoint_manager: Optional[Any] = _DEFAULT_CHECKPOINT,
    ) -> None:
        self.root_path = (root_path or Path.cwd()).resolve()
        self.workspace_path = (workspace_path or self.root_path).resolve()
        self.event_stream = event_stream or EventStream()
        self.pending_approval_store = pending_approval_store

        if self.pending_approval_store is None and approval_callback is None:
            from ada.tools.approvals import PendingApprovalStore
            self.pending_approval_store = PendingApprovalStore(
                event_stream=self.event_stream,
                default_timeout=approval_timeout,
            )

        if self.pending_approval_store and getattr(self.pending_approval_store, "event_stream", None) is None:
            self.pending_approval_store.event_stream = self.event_stream

        eff_approval_callback = approval_callback
        if eff_approval_callback is None and self.pending_approval_store is not None:
            eff_approval_callback = self.pending_approval_store.request_approval

        if router is not None:
            self.router = router
            self.orchestrator = router.orchestrator
            self.loop = router.loop
            self.workspace = self.workspace_path
            self.loop.event_stream = self.event_stream
            if hasattr(self.orchestrator, "event_stream"):
                self.orchestrator.event_stream = self.event_stream
            if checkpoint_manager is not _DEFAULT_CHECKPOINT:
                self.checkpoint_manager = checkpoint_manager
            else:
                self.checkpoint_manager = (
                    getattr(self.orchestrator, "checkpoint_manager", None)
                    or getattr(self.loop.dispatcher, "checkpoint_manager", None)
                )
        else:
            orchestrator, loop, ws = build_orchestrated_application(
                root=self.root_path,
                approval_callback=eff_approval_callback,
                workspace_override=self.workspace_path,
                pending_approval_store=self.pending_approval_store,
                checkpoint_manager=checkpoint_manager,
                event_stream=self.event_stream,
            )
            self.orchestrator = orchestrator
            self.loop = loop
            self.workspace = ws
            self.loop.event_stream = self.event_stream
            if hasattr(self.orchestrator, "event_stream"):
                self.orchestrator.event_stream = self.event_stream
            self.router = ExecutionRouter(self.loop, self.orchestrator)
            self.checkpoint_manager = getattr(self.orchestrator, "checkpoint_manager", None)

        self.session_store = session_store or SQLiteSessionStore(self.workspace / ".ada/sessions.sqlite3")
        if hasattr(self.orchestrator, "session_store") and getattr(self.orchestrator, "session_store", None) is None:
            self.orchestrator.session_store = self.session_store
        if hasattr(self.loop, "dispatcher") and self.loop.dispatcher is not None:
            if getattr(self.loop.dispatcher, "session_store", None) is None:
                self.loop.dispatcher.session_store = self.session_store
            if (
                hasattr(self.orchestrator, "policy_engine")
                and getattr(self.orchestrator, "policy_engine", None) is None
                and getattr(self.loop.dispatcher, "policy_engine", None) is not None
            ):
                self.orchestrator.policy_engine = self.loop.dispatcher.policy_engine
        self._active_sessions: Dict[str, Tuple[Session, AgentState]] = {}


    def subscribe(
        self,
        callback: Callable[[Event], None],
        session_id: Optional[str] = None,
    ) -> SubscriptionHandle:
        """Subscribes a callback to EventStream for session_id or globally."""
        return self.event_stream.subscribe(callback, session_id=session_id)

    def unsubscribe(self, handle: SubscriptionHandle) -> None:
        """Unsubscribes a handle from EventStream."""
        self.event_stream.unsubscribe(handle)

    def start_session(
        self,
        session_id: Optional[str] = None,
        mode: str = "CODE",
    ) -> SessionState:
        """
        Starts or resumes a session. Loads existing history from SessionStore if session_id is provided.
        Returns the canonical SessionState.
        """
        clean_mode = (mode or "CODE").strip().upper()
        if not ModeRegistry.has(clean_mode):
            raise ValueError(f"Invalid mode '{mode}'. Mode must be registered in ModeRegistry.")

        existing_session = None
        if session_id:
            existing_session = self.session_store.load(session_id)

        if existing_session is not None:
            session = existing_session
            self._recover_session_authorization(session)
        else:
            sid = session_id or uuid.uuid4().hex
            session = Session(session_id=sid, messages=[], workspace_path=str(self.workspace))

        state = AgentState()
        state.session_id = session.session_id
        state.messages = list(session.messages)

        # Update active mode on canonical SessionState & sync dispatcher
        session.state.active_mode = clean_mode
        self._active_sessions[session.session_id] = (session, state)
        if hasattr(self.loop, "dispatcher") and self.loop.dispatcher:
            self.loop.dispatcher.active_mode = clean_mode
            self.loop.dispatcher.active_session_id = session.session_id

        # Persist session initial state & emit SESSION_STARTED
        self.session_store.save(session)
        try:
            self.event_stream.publish(
                Event.create(
                    session_id=session.session_id,
                    event_type=EventType.SESSION_STARTED,
                    payload={"mode": clean_mode, "workspace_path": str(self.workspace)},
                )
            )
        except Exception:
            pass
        return session.state

    def set_session_mode(self, session_id: str, mode: str) -> SessionState:
        """
        Formally updates active mode on SessionState, persists change, and emits STATE_CHANGE event.
        Raises ValueError if mode is invalid or session not found.
        """
        clean_mode = (mode or "").strip().upper()
        if not ModeRegistry.has(clean_mode):
            raise ValueError(f"Invalid mode '{mode}'. Mode must be registered in ModeRegistry.")

        if session_id in self._active_sessions:
            session, state = self._active_sessions[session_id]
        else:
            session = self.session_store.load(session_id)
            if session is None:
                raise ValueError(f"Session not found: {session_id}")
            state = AgentState()
            state.session_id = session_id
            state.messages = list(session.messages)
            self._active_sessions[session_id] = (session, state)

        old_mode = session.state.active_mode
        session.state.active_mode = clean_mode

        if hasattr(self.loop, "dispatcher") and self.loop.dispatcher:
            self.loop.dispatcher.active_mode = clean_mode
            self.loop.dispatcher.active_session_id = session_id

        self.session_store.save(session)

        try:
            self.event_stream.publish(
                Event.create(
                    session_id=session_id,
                    event_type=EventType.STATE_CHANGE,
                    payload={
                        "change_type": "mode_changed",
                        "old_mode": old_mode,
                        "new_mode": clean_mode,
                    },
                )
            )
        except Exception:
            pass

        return session.state

    def send_message(
        self,
        session_id: str,
        prompt: str,
        on_event: Optional[Callable[[Any], None]] = None,
    ) -> HostResult:
        """
        Executes a user message by delegating routing to ExecutionRouter.
        Updates conversation state and persists the session.
        Legacy on_event callbacks are adapted via temporary session-isolated EventStream subscription.
        """
        if session_id not in self._active_sessions:
            loaded = self.session_store.load(session_id)
            if loaded is None:
                raise ValueError(f"Session not found: {session_id}")
            self._recover_session_authorization(loaded)
            state = AgentState()
            state.session_id = session_id
            state.messages = list(loaded.messages)
            self._active_sessions[session_id] = (loaded, state)

        session, state = self._active_sessions[session_id]
        state.session_id = session_id

        # Sync active mode on dispatcher before execution
        if hasattr(self.loop, "dispatcher") and self.loop.dispatcher:
            self.loop.dispatcher.active_mode = session.state.active_mode
            self.loop.dispatcher.active_session_id = session_id

        sub_handle = None
        if on_event:
            def legacy_adapter(evt: Event) -> None:
                agent_evt = AgentEvent.make(
                    evt.type.value,
                    str(evt.payload.get("message", evt.type.value)),
                    dict(evt.payload),
                )
                on_event(agent_evt)

            sub_handle = self.event_stream.subscribe(legacy_adapter, session_id=session_id)

        try:
            self.event_stream.publish(
                Event.create(
                    session_id=session_id,
                    event_type=EventType.MESSAGE_RECEIVED,
                    payload={"prompt": prompt},
                )
            )

            mode_used, output_text, success, status = self.router.route_and_execute(
                prompt, state=state, on_event=on_event
            )

            session.messages = list(state.messages)
            goal_eval_dict = None
            if mode_used == "planned_orchestration":
                last_plan = getattr(self.orchestrator, "last_executed_plan", None)
                if last_plan is not None and session.state is not None:
                    session.state.active_plan = last_plan
                last_eval = getattr(self.orchestrator, "last_goal_evaluation", None)
                if last_eval is not None and hasattr(last_eval, "to_dict"):
                    goal_eval_dict = last_eval.to_dict()
            self.session_store.save(session)

            summary_text = output_text[:200] if output_text else ""
            ev_status_type = EventType.SESSION_COMPLETED if success else EventType.SESSION_FAILED
            if status == "cancelled":
                ev_status_type = EventType.SESSION_CANCELLED

            self.event_stream.publish(
                Event.create(
                    session_id=session_id,
                    event_type=ev_status_type,
                    payload={"status": status, "success": success, "summary": summary_text},
                )
            )

            res_meta: Dict[str, Any] = {"cancelled": state.cancelled}
            if goal_eval_dict is not None:
                res_meta["goal_evaluation"] = goal_eval_dict

            return HostResult(
                session_id=session_id,
                success=success,
                status=status,
                output=output_text,
                summary=summary_text,
                mode_used=mode_used,
                iterations=state.iterations,
                errors=state.consecutive_errors,
                metadata=res_meta,
            )
        finally:
            if sub_handle is not None:
                self.event_stream.unsubscribe(sub_handle)

    def cancel_execution(self, session_id: str) -> bool:
        if self.pending_approval_store:
            self.pending_approval_store.expire_session(session_id)
        if session_id in self._active_sessions:
            _, state = self._active_sessions[session_id]
            state.cancelled = True
            self.event_stream.publish(
                Event.create(
                    session_id=session_id,
                    event_type=EventType.SESSION_CANCELLED,
                    payload={"requested": True},
                )
            )
            return True
        return False

    def resolve_approval(
        self,
        request_id: str,
        approved: bool,
        session_id: Optional[str] = None,
    ) -> bool:
        """
        Formally resolves a pending approval request in PendingApprovalStore.
        Returns True if request existed and was PENDING; False otherwise.
        """
        if self.pending_approval_store:
            return self.pending_approval_store.resolve_approval(
                request_id,
                approved,
                session_id=session_id,
            )
        return False


    def close_session(self, session_id: str) -> None:
        if session_id in self._active_sessions:
            session, _ = self._active_sessions.pop(session_id)
            self.session_store.save(session)

    def _recover_session_authorization(self, session: Session) -> Optional[Any]:
        """
        Controlled Session Authorization Recovery Protocol (A.2.3-B.3).
        Enforces strict separation: RESTORE -> AUTHORIZE -> APPROVE -> RESUME.
        Performs structural, identity, and workspace eligibility checks.
        Mints fresh AuthorizedPlanScope via PlanValidator.authorize() when eligible.
        """
        if session is None or session.state is None:
            if hasattr(self.orchestrator, "active_scope"):
                self.orchestrator.active_scope = None
            return None

        state = session.state
        plan = state.active_plan
        intent = state.execution_intent

        # 4.1 Legacy session / no execution state -> RESTORE YES, EXECUTION NONE, SCOPE NONE, RESUME NO
        if plan is None and intent is None:
            if hasattr(self.orchestrator, "active_scope"):
                self.orchestrator.active_scope = None
            return None

        # 4.2 / T2 Missing Execution Intent when plan is present -> Fail closed
        if plan is not None and intent is None:
            plan.state = PlanState.FAILED
            plan.metadata["cancellation_reason"] = "MISSING_EXECUTION_INTENT"
            if hasattr(self.orchestrator, "active_scope"):
                self.orchestrator.active_scope = None
            self.session_store.save(session)
            return None

        # 4.2 / T3 Identity mismatch (plan.intent_id != intent.intent_id) -> Fail closed
        if plan is not None and intent is not None:
            plan_intent_id = getattr(plan, "intent_id", None)
            intent_intent_id = getattr(intent, "intent_id", None)
            if not plan_intent_id or not intent_intent_id or plan_intent_id != intent_intent_id:
                plan.state = PlanState.FAILED
                plan.metadata["cancellation_reason"] = "IDENTITY_MISMATCH"
                if hasattr(self.orchestrator, "active_scope"):
                    self.orchestrator.active_scope = None
                self.session_store.save(session)
                return None

        # 11 / T15 / T16 Workspace Eligibility check
        persisted_ws = (
            getattr(session.state, "workspace_path", "")
            or getattr(session.state.metadata, "get", lambda k, d="": "")("workspace_path", "")
            or getattr(session, "workspace_path", "")
            or ""
        ).strip()
        ws_eligible = True
        if persisted_ws:
            try:
                res_persisted = Path(persisted_ws).resolve()
                res_current = Path(self.workspace).resolve()
                if res_persisted != res_current or not res_persisted.exists() or not res_persisted.is_dir():
                    ws_eligible = False
            except Exception:
                ws_eligible = False
        else:
            try:
                res_current = Path(self.workspace).resolve()
                if not res_current.exists() or not res_current.is_dir():
                    ws_eligible = False
            except Exception:
                ws_eligible = False

        if plan is not None and not ws_eligible:
            if plan.state in (
                PlanState.VALIDATED,
                PlanState.RUNNING,
                PlanState.REPLANNING,
                PlanState.BLOCKED,
                PlanState.WAITING_FOR_APPROVAL,
            ):
                plan.state = PlanState.FAILED
                plan.metadata["cancellation_reason"] = "WORKSPACE_UNAVAILABLE"
            if hasattr(self.orchestrator, "active_scope"):
                self.orchestrator.active_scope = None
            self.session_store.save(session)
            return None

        # 5 / T4, T5, T6 Terminal Plans (COMPLETED, FAILED, CANCELLED) -> Historical, SCOPE NONE
        if plan.state in (PlanState.COMPLETED, PlanState.FAILED, PlanState.CANCELLED):
            if hasattr(self.orchestrator, "active_scope"):
                self.orchestrator.active_scope = None
            return None

        # 6 / T7, T8 Interrupted Execution (RUNNING, REPLANNING) -> G.3 read-only reconciliation + FAILED fail-closed
        if plan.state in (PlanState.RUNNING, PlanState.REPLANNING):
            try:
                from ada.core.models import CertaintyState
                from ada.recovery.advisor import RecoveryAdvisor
                from ada.recovery.classification import RecoveryClassifier
                from ada.recovery.evidence import EvidenceCollector
                from ada.recovery.projection import TrajectoryProjectionEngine
                from ada.recovery.reconciliation import ExecutionReconciliation, PhysicalMatchStatus, PhysicalReconciler

                collector = getattr(self.orchestrator, "evidence_collector", None) or EvidenceCollector()
                target_paths = list(getattr(plan, "affected_paths", []) or [])
                evidence = collector.collect(
                    session_id=session.session_id,
                    workspace_root=self.workspace,
                    target_paths=target_paths,
                    checkpoint_manager=self.checkpoint_manager,
                )
                advisor = RecoveryAdvisor()
                proposal = None
                if hasattr(self.session_store, "list_trajectory_events"):
                    events = self.session_store.list_trajectory_events(session.session_id)
                    if events:
                        proj = TrajectoryProjectionEngine().project(events)
                        assessment = PhysicalReconciler().reconcile(proj, evidence)
                        if assessment.execution_reconciliations:
                            last_exec_id, last_rec = next(reversed(assessment.execution_reconciliations.items()))
                            cert = RecoveryClassifier().classify(last_rec)
                            proposal = advisor.advise(
                                session_id=session.session_id,
                                execution_id=last_exec_id,
                                certainty=cert,
                                reconciliation=last_rec,
                            )
                if proposal is None:
                    mutated = any(not wf.no_mutation_evidence for wf in evidence.workspace_facts.values()) if evidence.workspace_facts else False
                    rec = ExecutionReconciliation(
                        execution_id=f"interrupted_{plan.plan_id}",
                        action_id="interrupted_shutdown",
                        historical_status="STARTED",
                        physical_match=PhysicalMatchStatus.CONFLICTING if mutated else PhysicalMatchStatus.UNKNOWN,
                        baseline_unchanged=not mutated,
                        physical_mutation_detected=mutated,
                        verification_passed=None,
                    )
                    cert = CertaintyState.CONFLICTING_PHYSICAL_STATE if mutated else CertaintyState.UNKNOWN_PHYSICAL_STATE
                    proposal = advisor.advise(
                        session_id=session.session_id,
                        execution_id=rec.execution_id,
                        certainty=cert,
                        reconciliation=rec,
                    )
                plan.metadata["recovery_proposal"] = {
                    "execution_id": proposal.execution_id,
                    "action": proposal.proposed_decision.action.value,
                    "certainty": proposal.certainty_state.value,
                    "rationale": proposal.rationale,
                    "requires_human_approval": proposal.requires_human_approval,
                }
            except Exception:
                pass

            plan.state = PlanState.FAILED
            plan.metadata["cancellation_reason"] = "PROCESS_INTERRUPTED_AT_SHUTDOWN"
            if hasattr(self.orchestrator, "active_scope"):
                self.orchestrator.active_scope = None
            self.session_store.save(session)
            try:
                self.event_stream.publish(
                    Event.create(
                        session_id=session.session_id,
                        event_type=EventType.STATE_CHANGE,
                        payload={
                            "event_name": "SESSION_INTERRUPTED_RECONCILED",
                            "plan_id": plan.plan_id,
                            "recovery_proposal": plan.metadata.get("recovery_proposal"),
                        },
                    )
                )
            except Exception:
                pass
            return None

        # 8 / T10 DRAFT plan with 0 or more steps -> RESTORE YES, AUTHORIZATION NO, RESUME NO
        if plan.state == PlanState.DRAFT:
            if hasattr(self.orchestrator, "active_scope"):
                self.orchestrator.active_scope = None
            return None

        # 7, 9, 10 / T9, T11, T12, T13, T14 Resumable candidate (VALIDATED, BLOCKED, WAITING_FOR_APPROVAL)
        if plan.state in (PlanState.VALIDATED, PlanState.BLOCKED, PlanState.WAITING_FOR_APPROVAL):
            validator = getattr(self.orchestrator, "validator", None)
            if not validator:
                plan.state = PlanState.FAILED
                plan.metadata["cancellation_reason"] = "VALIDATOR_UNAVAILABLE"
                if hasattr(self.orchestrator, "active_scope"):
                    self.orchestrator.active_scope = None
                self.session_store.save(session)
                return None

            try:
                fresh_scope = validator.authorize(plan, intent)
            except Exception as auth_err:
                plan.state = PlanState.FAILED
                plan.metadata["cancellation_reason"] = f"RECOVERY_AUTHORIZATION_FAILED: {auth_err}"
                if hasattr(self.orchestrator, "active_scope"):
                    self.orchestrator.active_scope = None
                self.session_store.save(session)
                return None

            if hasattr(self.orchestrator, "active_scope"):
                self.orchestrator.active_scope = fresh_scope

            # 10 / T13, T14 WAITING_FOR_APPROVAL handling: request fresh approval in store idempotently
            if plan.state == PlanState.WAITING_FOR_APPROVAL:
                if self.pending_approval_store:
                    from ada.tools.approvals import PendingApproval, ApprovalTarget, ApprovalState
                    existing_reqs = self.pending_approval_store.get_pending_requests(session.session_id)
                    matching_req = None
                    for r in existing_reqs:
                        if (
                            getattr(r, "target_type", None) == ApprovalTarget.PLAN
                            and getattr(r, "target_name", None) == plan.plan_id
                            and getattr(r, "status", None) == ApprovalState.PENDING
                        ):
                            matching_req = r
                            break

                    if matching_req:
                        plan.metadata["approval_request_id"] = matching_req.request_id
                    else:
                        req_id = f"appr_plan_{uuid.uuid4().hex[:8]}"
                        target_paths = list(getattr(plan, "target_files", []) or [])
                        for step in plan.steps:
                            for p in getattr(step, "affected_paths", []):
                                p_str = str(p)
                                if p_str not in target_paths:
                                    target_paths.append(p_str)
                        plan_details = {
                            "plan_id": plan.plan_id,
                            "goal": plan.goal,
                            "target_paths": target_paths,
                            "steps_summary": [
                                {
                                    "id": step.id,
                                    "objective": step.objective,
                                    "allowed_tools": list(step.allowed_tools),
                                    "affected_paths": list(getattr(step, "affected_paths", [])),
                                }
                                for step in plan.steps
                            ],
                        }
                        pending_req = PendingApproval(
                            request_id=req_id,
                            target_type=ApprovalTarget.PLAN,
                            target_name=plan.plan_id,
                            details=plan_details,
                            session_id=session.session_id,
                            status=ApprovalState.PENDING,
                        )
                        lock = getattr(self.pending_approval_store, "_lock", None)
                        if lock:
                            with lock:
                                self.pending_approval_store._pending[req_id] = pending_req
                        plan.metadata["approval_request_id"] = req_id

            return fresh_scope

        return None

    def get_session(self, session_id: str) -> Optional[SessionState]:
        if session_id in self._active_sessions:
            return self._active_sessions[session_id][0].state
        loaded = self.session_store.load(session_id)
        if loaded:
            self._recover_session_authorization(loaded)
            return loaded.state
        return None

    def list_sessions(self) -> List[str]:
        return self.session_store.list_ids()

    def check_connection(self) -> Dict[str, Any]:
        try:
            self.loop.model.check_connection()
            model_name = getattr(self.loop.model, "model", "configured model")
            return {"status": "ok", "model": model_name}
        except Exception as error:
            return {"status": "error", "error": str(error)}

    def fetch_web(self, url: str) -> str:
        res = self.loop.dispatcher.dispatch(
            "fetch_web",
            {"url": url, "purpose": "CLI connectivity check"},
            return_observation=True,
        )
        if res.success:
            return res.output
        raise RuntimeError(res.error or "Web fetch failed")

    def search_web(self, query: str) -> str:
        res = self.loop.dispatcher.dispatch(
            "search_web",
            {"query": query},
            return_observation=True,
        )
        if res.success:
            return res.output
        raise RuntimeError(res.error or "Web search failed")
