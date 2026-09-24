import pytest
from unittest.mock import MagicMock
from pathlib import Path

from ada.core.models import CertaintyState, RecoveryAction, RecoveryDecision
from ada.orchestrator import PlanDrivenOrchestrator, RecoveryDispatchResult
from ada.recovery.advisor import RecoveryAdvisor, RecoveryDecisionProposal
from ada.recovery.reconciliation import ExecutionReconciliation, PhysicalMatchStatus


@pytest.fixture
def mock_orchestrator(tmp_path: Path) -> PlanDrivenOrchestrator:
    planner = MagicMock()
    agent_loop = MagicMock()
    verification_engine = MagicMock()
    validator = MagicMock()
    cm = MagicMock()
    manifest = MagicMock()
    manifest.session_id = "sess_123"
    manifest.records = {}
    manifest.status = "ACTIVE"
    cm.checkpoints = {"cp_test": manifest}
    cm.active_checkpoint_id = "cp_test"
    cm.rollback.return_value = MagicMock(success=True, status="COMPLETED", restored_files=[], removed_files=[])

    from ada.domain.plan import StructuredPlan, PlanStep, PlanStepState
    orch = PlanDrivenOrchestrator(
        planner=planner,
        agent_loop=agent_loop,
        verification_engine=verification_engine,
        validator=validator,
        workspace=tmp_path,
        checkpoint_manager=cm,
    )
    orch.current_plan = StructuredPlan(
        plan_id="plan_123",
        intent_id="intent_123",
        goal="Test goal",
        steps=[PlanStep(id="step_123", objective="Test step", status=PlanStepState.FAILED)],
    )
    return orch


def test_1_dispatch_all_recovery_actions(mock_orchestrator: PlanDrivenOrchestrator):
    """Verifies that all 7 canonical RecoveryActions dispatch cleanly to their handlers."""
    actions = [
        RecoveryAction.CONTINUE,
        RecoveryAction.RETRY,
        RecoveryAction.ROLLBACK,
        RecoveryAction.REPLAN,
        RecoveryAction.RECONCILE,
        RecoveryAction.WAIT,
        RecoveryAction.HUMAN_INTERVENTION,
    ]
    for act in actions:
        proposal = RecoveryDecisionProposal(
            session_id="sess_123",
            execution_id="exec_123",
            proposed_decision=RecoveryDecision(action=act, rationale=f"Test {act.value}"),
            certainty_state=CertaintyState.KNOWN_SUCCESS,
            rationale=f"Test {act.value}",
        )
        kwargs = {"tool_name": "read_files"} if act == RecoveryAction.RETRY else {}
        res = mock_orchestrator.resolve_recovery_proposal(proposal, **kwargs)
        assert res.success is True
        assert res.action == act
        assert res.status in ("DISPATCHED", "COMPLETED")
        assert res.handler.startswith("_resolve_")


def test_2_unknown_recovery_action(mock_orchestrator: PlanDrivenOrchestrator):
    """Verifies that an unknown or unsupported action fails closed with REJECTED status."""
    res = mock_orchestrator.resolve_recovery_proposal("UNSUPPORTED_ACTION_TYPE")
    assert res.success is False
    assert res.action is None
    assert res.status == "REJECTED"
    assert res.handler == "unknown"
    assert "Unsupported" in res.rationale
    assert res.metadata["reason"] == "UNKNOWN_ACTION"


def test_3_missing_proposal(mock_orchestrator: PlanDrivenOrchestrator):
    """Verifies that proposal=None returns controlled REJECTED result."""
    res = mock_orchestrator.resolve_recovery_proposal(None)
    assert res.success is False
    assert res.action is None
    assert res.status == "REJECTED"
    assert res.handler == "none"
    assert res.metadata["reason"] == "MISSING_PROPOSAL"


def test_4_proposal_not_executable_by_g3_handled_by_orchestrator(mock_orchestrator: PlanDrivenOrchestrator):
    """Verifies that a proposal marked is_executable_by_g3=False is processed cleanly by Orchestrator."""
    proposal = RecoveryDecisionProposal(
        session_id="sess_123",
        execution_id="exec_123",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="G.3 proposal"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="G.3 proposal",
        is_executable_by_g3=False,
    )
    res = mock_orchestrator.resolve_recovery_proposal(proposal, tool_name="read_files")
    assert res.success is True
    assert res.action == RecoveryAction.RETRY
    assert res.handler == "_resolve_retry"


def test_5_recovery_advisor_purity():
    """Verifies RecoveryAdvisor produces proposals without side-effects or execution engine calls."""
    advisor = RecoveryAdvisor()
    reconciliation = ExecutionReconciliation(
        execution_id="exec_123",
        action_id="act_123",
        historical_status="FAILED",
        physical_match=PhysicalMatchStatus.UNKNOWN,
        baseline_unchanged=True,
        physical_mutation_detected=False,
        verification_passed=None,
    )
    proposal = advisor.advise(
        session_id="sess_123",
        execution_id="exec_123",
        certainty=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        reconciliation=reconciliation,
    )
    assert isinstance(proposal, RecoveryDecisionProposal)
    assert proposal.is_executable_by_g3 is False
    assert not hasattr(advisor, "execute")
    assert not hasattr(advisor, "dispatcher")


def test_6_dispatch_retry_requires_policy_engine(mock_orchestrator: PlanDrivenOrchestrator):
    """Verifies RETRY handler specifies PolicyEngine governance requirement."""
    proposal = RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry safe")
    res = mock_orchestrator.resolve_recovery_proposal(proposal, tool_name="read_files")
    assert res.success is True
    assert res.action == RecoveryAction.RETRY
    assert res.metadata["governance_path"] == "POLICY_ENGINE_REQUIRED"
    assert res.metadata["requires_reauthorization"] is True


def test_7_dispatch_rollback_pathway(mock_orchestrator: PlanDrivenOrchestrator):
    """Verifies ROLLBACK handler specifies internal governed checkpoint pathway."""
    proposal = RecoveryDecision(action=RecoveryAction.ROLLBACK, rationale="Rollback needed")
    res = mock_orchestrator.resolve_recovery_proposal(proposal, session_id="sess_123")
    assert res.success is True
    assert res.action == RecoveryAction.ROLLBACK
    assert res.handler == "_resolve_rollback"


def test_8_dispatch_replan_fresh_scope_required(mock_orchestrator: PlanDrivenOrchestrator):
    """Verifies REPLAN handler specifies fresh AuthorizedPlanScope requirement."""
    proposal = RecoveryDecision(action=RecoveryAction.REPLAN, rationale="Replan step")
    res = mock_orchestrator.resolve_recovery_proposal(proposal)
    assert res.success is True
    assert res.action == RecoveryAction.REPLAN
    assert res.metadata["requires_fresh_authorized_scope"] is True


def test_9_dispatch_reconcile_read_only(mock_orchestrator: PlanDrivenOrchestrator):
    """Verifies RECONCILE handler specifies read-only status without PolicyEngine requirement."""
    proposal = RecoveryDecision(action=RecoveryAction.RECONCILE, rationale="Read-only assessment")
    res = mock_orchestrator.resolve_recovery_proposal(proposal)
    assert res.success is True
    assert res.action == RecoveryAction.RECONCILE
    assert res.metadata["read_only"] is True
    assert res.metadata["policy_engine_required"] is False


def test_10_dispatch_wait_control_transition(mock_orchestrator: PlanDrivenOrchestrator):
    """Verifies WAIT handler specifies persistent control transition."""
    proposal = RecoveryDecision(action=RecoveryAction.WAIT, rationale="Waiting for approval")
    res = mock_orchestrator.resolve_recovery_proposal(proposal)
    assert res.success is True
    assert res.action == RecoveryAction.WAIT
    assert res.metadata["control_transition"] is True
    assert res.metadata["persistent_wait"] is True


def test_11_dispatch_human_intervention_no_policy_bypass(mock_orchestrator: PlanDrivenOrchestrator):
    """Verifies HUMAN_INTERVENTION handler specifies no policy engine bypass."""
    proposal = RecoveryDecision(action=RecoveryAction.HUMAN_INTERVENTION, rationale="Human intervention required")
    res = mock_orchestrator.resolve_recovery_proposal(proposal)
    assert res.success is True
    assert res.action == RecoveryAction.HUMAN_INTERVENTION
    assert res.metadata["requires_human_input"] is True
    assert res.metadata["bypass_policy_engine"] is False


def test_12_dispatch_continue_control_transition(mock_orchestrator: PlanDrivenOrchestrator):
    """Verifies CONTINUE handler specifies pure control transition."""
    proposal = RecoveryDecision(action=RecoveryAction.CONTINUE, rationale="Continue plan")
    res = mock_orchestrator.resolve_recovery_proposal(proposal)
    assert res.success is True
    assert res.action == RecoveryAction.CONTINUE
    assert res.metadata["control_transition"] is True


def test_13_absence_of_local_runtime_calls_from_advisor():
    """Verifies RecoveryAdvisor imports and methods contain zero LocalRuntime dependencies."""
    import inspect
    import ada.recovery.advisor as adv_mod
    src = inspect.getsource(adv_mod)
    assert "LocalRuntime" not in src
    assert "process.py" not in src


def test_14_absence_of_tool_dispatcher_calls_from_advisor():
    """Verifies RecoveryAdvisor imports and methods contain zero ToolDispatcher dependencies."""
    import inspect
    import ada.recovery.advisor as adv_mod
    src = inspect.getsource(adv_mod)
    assert "ToolDispatcher" not in src
    assert "dispatcher.py" not in src


def test_15_absence_of_approved_execution_request_from_advisor():
    """Verifies RecoveryAdvisor does not create ApprovedExecutionRequest objects."""
    import inspect
    import ada.recovery.advisor as adv_mod
    src = inspect.getsource(adv_mod)
    assert "ApprovedExecutionRequest" not in src
