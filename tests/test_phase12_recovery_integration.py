"""
Phase 1.2-B — Live G.3 / G.4 Recovery Integration Tests.
Exercises all 6 G.4 actions (RETRY, ROLLBACK, REPLAN, RECONCILE, WAIT, HUMAN_INTERVENTION)
with real PolicyEngine (CODE mode), real EvidenceCollector/PhysicalReconciler/RecoveryAdvisor,
live PlanDrivenOrchestrator.run_planned_task() failure assessment, and HostController
crash-recovery reconciliation.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
from ada.checkpoint.manager import CheckpointManager
from ada.core.controller import HostController
from ada.core.models import CertaintyState, RecoveryAction, RecoveryDecision
from ada.core.router import ExecutionRouter
from ada.domain.goal import AcceptanceCriteriaType, AcceptanceCriterion, Goal
from ada.domain.intent import ExecutionIntent, IntentMode
from ada.domain.plan import PlanState, PlanStep, StructuredPlan
from ada.evaluation.evaluator import DeterministicGoalEvaluator
from ada.events.stream import EventStream
from ada.events.types import EventType
from ada.models.base import ModelResponse
from ada.models.capabilities import ModelCapabilities
from ada.orchestrator import PlanDrivenOrchestrator
from ada.planning.validator import PlanValidator
from ada.recovery.advisor import RecoveryDecisionProposal
from ada.recovery.evidence import EvidenceCollector
from ada.security.capabilities import Capability as LegacyCapability
from ada.security.permissions import Policy
from ada.security.policy_engine import PolicyEngine
from ada.sessions.models import Session
from ada.sessions.sqlite import SQLiteSessionStore
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.bootstrap import build_canonical_tool_registry
from ada.tools.dispatcher import ToolDispatcher
from ada.verification.engine import FileExistsCheck, VerificationEngine, VerificationSpec


class _NoOpModel:
    model = "local-noop"
    capabilities = ModelCapabilities(tool_calling=True, structured_output=True)

    def complete(self, messages, tools=None, response_format=None):
        return ModelResponse(text="No-op", tool_calls=(), finish_reason="stop")

    def check_connection(self):
        return None


def _build_orchestrator(tmp_path: Path):
    policy = Policy(
        workspace_root=tmp_path,
        capabilities=frozenset({
            LegacyCapability.READ_FILES,
            LegacyCapability.WRITE_FILES,
            LegacyCapability.EXECUTE_COMMANDS,
            LegacyCapability.USE_GIT,
        }),
    )
    registry = build_canonical_tool_registry(workspace=tmp_path, policy=policy)
    pe = PolicyEngine(policy)
    stream = EventStream()
    cm = CheckpointManager(tmp_path, event_stream=stream)
    store = SQLiteSessionStore(tmp_path / ".ada" / "sessions.sqlite3")
    store.save(Session(session_id="sess_rec", messages=[], workspace_path=str(tmp_path)))

    dispatcher = ToolDispatcher(
        registry=registry,
        policy=policy,
        approvals=ApprovalManager(callback=lambda _p: True),
        audit=AuditLog(tmp_path / ".ada" / "audit.jsonl"),
        checkpoint_manager=cm,
        policy_engine=pe,
        active_mode="CODE",
        active_session_id="sess_rec",
        session_store=store,
    )
    loop = AgentLoop(model=_NoOpModel(), dispatcher=dispatcher, workspace=str(tmp_path), event_stream=stream)
    planner = MagicMock()
    validator = PlanValidator(workspace=tmp_path, tool_registry=registry)
    verifier = VerificationEngine(tmp_path)
    orch = PlanDrivenOrchestrator(
        planner=planner,
        agent_loop=loop,
        verification_engine=verifier,
        validator=validator,
        workspace=tmp_path,
        max_plan_revisions=1,
        event_stream=stream,
        checkpoint_manager=cm,
        policy_engine=pe,
        session_store=store,
        evidence_collector=EvidenceCollector(),
        goal_evaluator=DeterministicGoalEvaluator(),
    )
    return orch, store, cm, pe, stream, planner


def test_g4_all_six_recovery_handlers_real_policy_and_persistence(tmp_path: Path) -> None:
    (tmp_path / "doc.txt").write_text("original", encoding="utf-8")
    orch, store, cm, pe, stream, planner = _build_orchestrator(tmp_path)
    events = []
    stream.subscribe(lambda e: events.append(e), session_id="sess_rec")

    step1 = PlanStep(id="step_1", objective="Read doc", allowed_tools=["read_files"], affected_paths=["doc.txt"], verification_criteria=["read"])
    plan = StructuredPlan.create(goal="Read doc", steps=[step1])
    intent = ExecutionIntent(
        mode=IntentMode.DIRECT_EXECUTION,
        read_only=False,
        mutation_allowed=True,
        approval_required=False,
        test_allowed=True,
        destructive_allowed=False,
        target_paths=("doc.txt",),
    )
    plan.intent_id = intent.intent_id
    scope = orch.validator.authorize(plan, intent=intent)
    orch.current_plan = plan
    orch.active_scope = scope

    # 1. RECONCILE (read-only physical evidence collection)
    p_rec = RecoveryDecisionProposal("sess_rec", "ex_1", RecoveryDecision(RecoveryAction.RECONCILE, "Check disk"), CertaintyState.UNKNOWN_PHYSICAL_STATE, "Check disk")
    r_rec = orch.resolve_recovery_proposal(p_rec, session_id="sess_rec", target_paths=["doc.txt"])
    assert r_rec.success is True
    assert r_rec.metadata["read_only"] is True
    assert r_rec.metadata["workspace_facts"]["doc.txt"] is True

    # 2. RETRY (governed via real PolicyEngine in default CODE mode)
    p_ret = RecoveryDecisionProposal("sess_rec", "ex_2", RecoveryDecision(RecoveryAction.RETRY, "Retry read"), CertaintyState.UNKNOWN_PHYSICAL_STATE, "Retry read")
    r_ret = orch.resolve_recovery_proposal(
        p_ret,
        session_id="sess_rec",
        execution_intent=intent,
        tool_name="read_files",
        arguments={"paths": ["doc.txt"]},
        authorized_scope=scope,
        intent_id=intent.intent_id,
        plan_id=plan.plan_id,
        plan_revision=scope.plan_revision,
        step_id="step_1",
    )
    assert r_ret.success is True
    assert r_ret.status == "COMPLETED"

    # 3. ROLLBACK (governed via real PolicyEngine in default CODE mode + CheckpointManager)
    from ada.checkpoint.models import FileOperation
    cp = cm.create_checkpoint(session_id="sess_rec", step_id="step_1")
    cm.prepare_mutation(path="doc.txt")
    (tmp_path / "doc.txt").write_text("corrupted", encoding="utf-8")
    cm.record_post_mutation(path="doc.txt", operation=FileOperation.MODIFIED)
    p_rb = RecoveryDecisionProposal("sess_rec", "ex_3", RecoveryDecision(RecoveryAction.ROLLBACK, "Rollback"), CertaintyState.CONFLICTING_PHYSICAL_STATE, "Rollback")
    r_rb = orch.resolve_recovery_proposal(p_rb, session_id="sess_rec", execution_intent=intent, checkpoint_id=cp.checkpoint_id)
    assert r_rb.success is True
    assert (tmp_path / "doc.txt").read_text(encoding="utf-8") == "original"

    # 4. REPLAN (mints fresh AuthorizedPlanScope through _handle_replan)
    step2 = PlanStep(id="step_2", objective="Read doc v2", allowed_tools=["read_files"], affected_paths=["doc.txt"], verification_criteria=["read v2"])
    revised = StructuredPlan.create(goal="Read doc", steps=[step2])
    planner.replan.return_value = revised
    p_rp = RecoveryDecisionProposal("sess_rec", "ex_4", RecoveryDecision(RecoveryAction.REPLAN, "Replan"), CertaintyState.KNOWN_FAILURE, "Replan")
    r_rp = orch.resolve_recovery_proposal(
        p_rp,
        session_id="sess_rec",
        execution_intent=intent,
        current_plan=plan,
        failed_step=step1,
        active_scope=scope,
    )
    assert r_rp.success is True
    assert r_rp.status == "COMPLETED"
    assert r_rp.metadata["revised_plan_id"] == revised.plan_id

    # 5. WAIT (persists BLOCKED state + emits RECOVERY_WAIT)
    p_wait = RecoveryDecisionProposal("sess_rec", "ex_5", RecoveryDecision(RecoveryAction.WAIT, "Wait external"), CertaintyState.UNKNOWN_PHYSICAL_STATE, "Wait external")
    r_wait = orch.resolve_recovery_proposal(p_wait, session_id="sess_rec", current_plan=revised)
    assert r_wait.success is True
    assert revised.state == PlanState.BLOCKED
    assert revised.metadata["persistent_wait"] is True

    # 6. HUMAN_INTERVENTION (persists BLOCKED + requires_human_input + never bypasses PolicyEngine)
    p_hi = RecoveryDecisionProposal("sess_rec", "ex_6", RecoveryDecision(RecoveryAction.HUMAN_INTERVENTION, "Need user"), CertaintyState.CONFLICTING_PHYSICAL_STATE, "Need user")
    r_hi = orch.resolve_recovery_proposal(p_hi, session_id="sess_rec", current_plan=revised)
    assert r_hi.success is True
    assert r_hi.metadata["bypass_policy_engine"] is False
    assert revised.metadata["requires_human_input"] is True
    assert any(e.payload.get("event_name") == "HUMAN_INTERVENTION_REQUIRED" for e in events)


def test_orchestrator_failure_runs_g3_recovery_advisor_live(tmp_path: Path) -> None:
    orch, _store, _cm, _pe, stream, planner = _build_orchestrator(tmp_path)
    events = []
    stream.subscribe(lambda e: events.append(e), session_id="sess_rec")

    step1 = PlanStep(id="step_1", objective="Create missing.txt", allowed_tools=["apply_patch"], affected_paths=["missing.txt"], verification_criteria=["exists"])
    plan = StructuredPlan.create(goal="Create missing.txt", steps=[step1])
    planner.plan.return_value = plan
    planner.replan.return_value = plan

    goal = Goal(
        statement="Create missing.txt",
        user_request="Create missing.txt",
        criteria=(AcceptanceCriterion("Ensure missing.txt exists", AcceptanceCriteriaType.EXPLICIT, "c1"),),
    )
    res = orch.run_planned_task(
        objective=goal,
        state=AgentState(session_id="sess_rec"),
        verification_specs={"step_1": VerificationSpec([FileExistsCheck("missing.txt")])},
    )
    assert res.success is False
    assert "last_recovery_proposal" in res.executed_plan.metadata
    assert any(e.payload.get("event_name") == "RECOVERY_PROPOSED" for e in events)


def test_host_controller_interrupted_session_runs_g3_reconciliation(tmp_path: Path) -> None:
    orch, store, _cm, _pe, stream, _planner = _build_orchestrator(tmp_path)
    router = ExecutionRouter(orch.agent_loop, orch)
    controller = HostController(
        workspace_path=tmp_path,
        router=router,
        session_store=store,
        event_stream=stream,
    )

    intent = ExecutionIntent(
        mode=IntentMode.DIRECT_EXECUTION,
        read_only=False,
        mutation_allowed=True,
        approval_required=False,
        test_allowed=True,
        destructive_allowed=False,
        target_paths=("app.py",),
    )
    step1 = PlanStep(id="s1", objective="Edit app.py", allowed_tools=["apply_patch"], affected_paths=["app.py"], verification_criteria=["ok"])
    plan = StructuredPlan.create(goal="Edit app.py", steps=[step1])
    plan.intent_id = intent.intent_id
    plan.state = PlanState.RUNNING

    sess = Session(session_id="sess_crash", messages=[], workspace_path=str(tmp_path))
    sess.state.execution_intent = intent
    sess.state.active_plan = plan
    store.save(sess)

    # Simulate restart recovery via HostController.start_session()
    recovered_state = controller.start_session(session_id="sess_crash", mode="CODE")
    assert recovered_state.active_plan is not None
    assert recovered_state.active_plan.state == PlanState.FAILED
    assert recovered_state.active_plan.metadata.get("cancellation_reason") == "PROCESS_INTERRUPTED_AT_SHUTDOWN"
    proposal_meta = recovered_state.active_plan.metadata.get("recovery_proposal")
    assert proposal_meta is not None
    assert proposal_meta["action"] in {a.value for a in RecoveryAction}
    assert proposal_meta["requires_human_approval"] is True
