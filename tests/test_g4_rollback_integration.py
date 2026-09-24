import pytest
from pathlib import Path
from unittest.mock import MagicMock

from ada.checkpoint.manager import CheckpointManager
from ada.checkpoint.models import CheckpointStatus
from ada.core.models import CertaintyState, RecoveryAction, RecoveryDecision
from ada.events.models import Event
from ada.events.types import EventType
from ada.orchestrator import PlanDrivenOrchestrator, RecoveryDispatchResult
from ada.recovery.advisor import RecoveryAdvisor, RecoveryDecisionProposal
from ada.security.policy_engine import (
    PolicyDecision,
    PolicyEvaluationContext,
    PolicyVerdict,
)
from ada.verification.engine import VerificationEngine, VerificationResult, VerificationSpec, VerificationStatus


@pytest.fixture
def temp_workspace(tmp_path: Path):
    ws = (tmp_path / "workspace").resolve()
    ws.mkdir(parents=True, exist_ok=True)
    yield ws


@pytest.fixture
def mock_event_stream():
    stream = MagicMock()
    published_events = []

    def _publish(event):
        published_events.append(event)

    stream.publish = _publish
    stream.published_events = published_events
    return stream


def test_1_recovery_advisor_purity_rollback_proposal(temp_workspace: Path):
    """Test 1: RecoveryAdvisor produces ROLLBACK proposal without executing side-effects."""
    advisor = RecoveryAdvisor()
    reconciliation = MagicMock()
    checkpoint_fact = MagicMock()
    checkpoint_fact.manifest_exists = True
    checkpoint_fact.is_restorable = True

    proposal = advisor.advise(
        session_id="sess_rb_1",
        execution_id="exec_rb_1",
        certainty=CertaintyState.CONFLICTING_PHYSICAL_STATE,
        reconciliation=reconciliation,
        checkpoint_fact=checkpoint_fact,
    )

    assert proposal.proposed_decision.action == RecoveryAction.ROLLBACK
    assert proposal.is_executable_by_g3 is False
    assert not hasattr(advisor, "rollback")
    assert not hasattr(advisor, "checkpoint_manager")


def test_2_policy_engine_allow_invokes_checkpoint_rollback(temp_workspace: Path):
    """Test 2: PolicyEngine verdict ALLOW invokes CheckpointManager.rollback()."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    f = temp_workspace / "code.py"
    f.write_text("v1_clean", encoding="utf-8")

    cp_res = cm.create_checkpoint(session_id="sess_1", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    cm.prepare_mutation(ckpt_id, "code.py")
    f.write_text("v2_buggy", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "code.py")

    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(
        verdict=PolicyVerdict.ALLOW,
        reason="Rollback authorized by policy",
        action_name="rollback",
        mode="ACT",
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=MagicMock(),
        validator=MagicMock(),
        workspace=temp_workspace,
        checkpoint_manager=cm,
        policy_engine=policy_engine,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_1",
        execution_id="exec_1",
        proposed_decision=RecoveryDecision(action=RecoveryAction.ROLLBACK, rationale="Rollback needed"),
        certainty_state=CertaintyState.CONFLICTING_PHYSICAL_STATE,
        rationale="Conflict",
    )

    res = orch.resolve_recovery_proposal(proposal, session_id="sess_1", checkpoint_id=ckpt_id)

    assert res.success is True
    assert res.status == "COMPLETED"
    assert f.read_text(encoding="utf-8") == "v1_clean"
    assert policy_engine.evaluate.called


def test_3_policy_engine_deny_blocks_checkpoint_rollback(temp_workspace: Path):
    """Test 3: PolicyEngine verdict DENY prevents CheckpointManager.rollback() and workspace mutation."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    f = temp_workspace / "secure.txt"
    f.write_text("original_secret", encoding="utf-8")

    cp_res = cm.create_checkpoint(session_id="sess_1", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    cm.prepare_mutation(ckpt_id, "secure.txt")
    f.write_text("modified_by_ada", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "secure.txt")

    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(
        verdict=PolicyVerdict.DENY,
        reason="Security policy prohibits rollback operation",
        action_name="rollback",
        mode="ACT",
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=MagicMock(),
        validator=MagicMock(),
        workspace=temp_workspace,
        checkpoint_manager=cm,
        policy_engine=policy_engine,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_1",
        execution_id="exec_1",
        proposed_decision=RecoveryDecision(action=RecoveryAction.ROLLBACK, rationale="Rollback requested"),
        certainty_state=CertaintyState.CONFLICTING_PHYSICAL_STATE,
        rationale="Conflict",
    )

    res = orch.resolve_recovery_proposal(proposal, session_id="sess_1", checkpoint_id=ckpt_id)

    assert res.success is False
    assert res.status == "REJECTED_BY_POLICY"
    # File must NOT have been modified by rollback
    assert f.read_text(encoding="utf-8") == "modified_by_ada"
    assert cm.checkpoints[ckpt_id].status != CheckpointStatus.ROLLED_BACK


def test_4_successful_rollback_and_verification_trajectory_events(temp_workspace: Path, mock_event_stream):
    """Test 4: Successful rollback + verification emits ROLLBACK_STARTED and ROLLBACK_COMPLETED."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    f = temp_workspace / "app.py"
    f.write_text("def index(): return 200", encoding="utf-8")

    cp_res = cm.create_checkpoint(session_id="sess_1", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    cm.prepare_mutation(ckpt_id, "app.py")
    f.write_text("def index(): return 500", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "app.py")

    verification_engine = MagicMock()
    verification_engine.verify.return_value = VerificationResult(
        task_id="task_test_4",
        passed=True,
        status=VerificationStatus.PASSED,
        summary="Post-rollback file existence verified",
        details="All checks passed",
        checks=[],
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=verification_engine,
        validator=MagicMock(),
        workspace=temp_workspace,
        checkpoint_manager=cm,
        event_stream=mock_event_stream,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_1",
        execution_id="exec_1",
        proposed_decision=RecoveryDecision(action=RecoveryAction.ROLLBACK, rationale="Restore clean app"),
        certainty_state=CertaintyState.CONFLICTING_PHYSICAL_STATE,
        rationale="Conflict",
    )

    res = orch.resolve_recovery_proposal(proposal, session_id="sess_1", checkpoint_id=ckpt_id)

    assert res.success is True
    assert res.status == "COMPLETED"
    assert f.read_text(encoding="utf-8") == "def index(): return 200"

    event_names = [e.payload.get("event_name") for e in mock_event_stream.published_events if hasattr(e, "payload")]
    assert "ROLLBACK_STARTED" in event_names
    assert "ROLLBACK_COMPLETED" in event_names


def test_5_physical_rollback_failure_no_false_success(temp_workspace: Path):
    """Test 5: Physical rollback failure returns failure status without false success."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=MagicMock(),
        validator=MagicMock(),
        workspace=temp_workspace,
        checkpoint_manager=cm,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_1",
        execution_id="exec_1",
        proposed_decision=RecoveryDecision(action=RecoveryAction.ROLLBACK, rationale="Rollback missing cp"),
        certainty_state=CertaintyState.CONFLICTING_PHYSICAL_STATE,
        rationale="Conflict",
    )

    res = orch.resolve_recovery_proposal(proposal, session_id="sess_1", checkpoint_id="non_existent_cp")
    assert res.success is False
    assert res.status == "ROLLBACK_BLOCKED"
    assert res.metadata["reason"] == "CHECKPOINT_NOT_FOUND"


def test_6_verification_failure_prevents_rollback_completed_event(temp_workspace: Path, mock_event_stream):
    """Test 6: Executed != verified. Verification failure yields ROLLBACK_VERIFICATION_FAILED without ROLLBACK_COMPLETED."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    f = temp_workspace / "data.csv"
    f.write_text("id,val\n1,100", encoding="utf-8")

    cp_res = cm.create_checkpoint(session_id="sess_1", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    cm.prepare_mutation(ckpt_id, "data.csv")
    f.write_text("id,val\n1,200", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "data.csv")

    verification_engine = MagicMock()
    verification_engine.verify.return_value = VerificationResult(
        task_id="task_test_6",
        passed=False,
        status=VerificationStatus.FAILED,
        summary="Verification failed: hash mismatch on restored dataset",
        details="Verification failed",
        checks=[],
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=verification_engine,
        validator=MagicMock(),
        workspace=temp_workspace,
        checkpoint_manager=cm,
        event_stream=mock_event_stream,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_1",
        execution_id="exec_1",
        proposed_decision=RecoveryDecision(action=RecoveryAction.ROLLBACK, rationale="Rollback file"),
        certainty_state=CertaintyState.CONFLICTING_PHYSICAL_STATE,
        rationale="Conflict",
    )

    res = orch.resolve_recovery_proposal(proposal, session_id="sess_1", checkpoint_id=ckpt_id)

    assert res.success is False
    assert res.status == "ROLLBACK_VERIFICATION_FAILED"
    assert res.metadata["verified"] is False

    event_names = [e.payload.get("event_name") for e in mock_event_stream.published_events if hasattr(e, "payload")]
    assert "ROLLBACK_STARTED" in event_names
    assert "ROLLBACK_COMPLETED" not in event_names


def test_7_concurrent_user_modification_blocks_rollback(temp_workspace: Path):
    """Test 7: Post-ADA concurrent user edit blocks rollback and preserves user content."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    f = temp_workspace / "shared.txt"
    f.write_text("v1_pre", encoding="utf-8")

    cp_res = cm.create_checkpoint(session_id="sess_1", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    cm.prepare_mutation(ckpt_id, "shared.txt")
    f.write_text("v2_post_ada", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "shared.txt")

    # User modifies file concurrently
    f.write_text("v3_user_edit", encoding="utf-8")

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=MagicMock(),
        validator=MagicMock(),
        workspace=temp_workspace,
        checkpoint_manager=cm,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_1",
        execution_id="exec_1",
        proposed_decision=RecoveryDecision(action=RecoveryAction.ROLLBACK, rationale="Rollback shared"),
        certainty_state=CertaintyState.CONFLICTING_PHYSICAL_STATE,
        rationale="Conflict",
    )

    res = orch.resolve_recovery_proposal(proposal, session_id="sess_1", checkpoint_id=ckpt_id)

    assert res.success is False
    assert res.status in (CheckpointStatus.ROLLBACK_BLOCKED, "rollback_blocked", "ROLLBACK_BLOCKED")
    assert f.read_text(encoding="utf-8") == "v3_user_edit"


def test_8_non_existent_checkpoint_fails_closed(temp_workspace: Path):
    """Test 8: Non-existent checkpoint leaves workspace untouched."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    f = temp_workspace / "important.txt"
    f.write_text("important content", encoding="utf-8")

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=MagicMock(),
        validator=MagicMock(),
        workspace=temp_workspace,
        checkpoint_manager=cm,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_1",
        execution_id="exec_1",
        proposed_decision=RecoveryDecision(action=RecoveryAction.ROLLBACK, rationale="Invalid cp"),
        certainty_state=CertaintyState.CONFLICTING_PHYSICAL_STATE,
        rationale="Conflict",
    )

    res = orch.resolve_recovery_proposal(proposal, session_id="sess_1", checkpoint_id="invalid_cp_999")
    assert res.success is False
    assert res.status == "ROLLBACK_BLOCKED"
    assert f.read_text(encoding="utf-8") == "important content"


def test_9_checkpoint_session_mismatch_rejected(temp_workspace: Path):
    """Test 9: Checkpoint belonging to a different session is rejected."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    f = temp_workspace / "file.txt"
    f.write_text("v1", encoding="utf-8")

    cp_res = cm.create_checkpoint(session_id="sess_owner_A", step_id="step1")
    ckpt_id = cp_res.checkpoint_id

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=MagicMock(),
        validator=MagicMock(),
        workspace=temp_workspace,
        checkpoint_manager=cm,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_intruder_B",
        execution_id="exec_1",
        proposed_decision=RecoveryDecision(action=RecoveryAction.ROLLBACK, rationale="Cross session rollback"),
        certainty_state=CertaintyState.CONFLICTING_PHYSICAL_STATE,
        rationale="Conflict",
    )

    res = orch.resolve_recovery_proposal(proposal, session_id="sess_intruder_B", checkpoint_id=ckpt_id)
    assert res.success is False
    assert res.status == "ROLLBACK_BLOCKED"
    assert res.metadata["reason"] == "CHECKPOINT_SESSION_MISMATCH"


def test_10_multi_path_checkpoint_restoration(temp_workspace: Path):
    """Test 10: Multi-path checkpoint restores multiple mutated files accurately."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    f1 = temp_workspace / "a.py"
    f2 = temp_workspace / "b.py"
    f1.write_text("a_v1", encoding="utf-8")
    f2.write_text("b_v1", encoding="utf-8")

    cp_res = cm.create_checkpoint(session_id="sess_multi", step_id="step1")
    ckpt_id = cp_res.checkpoint_id

    cm.prepare_mutation(ckpt_id, "a.py")
    f1.write_text("a_v2", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "a.py")

    cm.prepare_mutation(ckpt_id, "b.py")
    f2.write_text("b_v2", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "b.py")

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=MagicMock(),
        validator=MagicMock(),
        workspace=temp_workspace,
        checkpoint_manager=cm,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_multi",
        execution_id="exec_multi",
        proposed_decision=RecoveryDecision(action=RecoveryAction.ROLLBACK, rationale="Rollback multi"),
        certainty_state=CertaintyState.CONFLICTING_PHYSICAL_STATE,
        rationale="Conflict",
    )

    res = orch.resolve_recovery_proposal(proposal, session_id="sess_multi", checkpoint_id=ckpt_id)
    assert res.success is True
    assert res.status == "COMPLETED"
    assert f1.read_text(encoding="utf-8") == "a_v1"
    assert f2.read_text(encoding="utf-8") == "b_v1"


def test_11_idempotent_repeated_rollback_request(temp_workspace: Path):
    """Test 11: Duplicate rollback request returns ALREADY_ROLLED_BACK without re-execution."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    f = temp_workspace / "item.txt"
    f.write_text("v1", encoding="utf-8")

    cp_res = cm.create_checkpoint(session_id="sess_1", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    cm.prepare_mutation(ckpt_id, "item.txt")
    f.write_text("v2", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "item.txt")

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=MagicMock(),
        validator=MagicMock(),
        workspace=temp_workspace,
        checkpoint_manager=cm,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_1",
        execution_id="exec_1",
        proposed_decision=RecoveryDecision(action=RecoveryAction.ROLLBACK, rationale="First attempt"),
        certainty_state=CertaintyState.CONFLICTING_PHYSICAL_STATE,
        rationale="Conflict",
    )

    res1 = orch.resolve_recovery_proposal(proposal, session_id="sess_1", checkpoint_id=ckpt_id)
    assert res1.success is True
    assert res1.status == "COMPLETED"

    # Second invocation for the same checkpoint
    res2 = orch.resolve_recovery_proposal(proposal, session_id="sess_1", checkpoint_id=ckpt_id)
    assert res2.success is True
    assert res2.status == "ALREADY_ROLLED_BACK"
    assert res2.metadata["already_completed"] is True


def test_12_trajectory_event_ordering(temp_workspace: Path, mock_event_stream):
    """Test 12: ROLLBACK_STARTED precedes CheckpointManager.rollback() call."""
    cm = CheckpointManager(workspace_root=temp_workspace)
    f = temp_workspace / "order.txt"
    f.write_text("init", encoding="utf-8")

    cp_res = cm.create_checkpoint(session_id="sess_order", step_id="step1")
    ckpt_id = cp_res.checkpoint_id
    cm.prepare_mutation(ckpt_id, "order.txt")
    f.write_text("modified", encoding="utf-8")
    cm.record_post_mutation(ckpt_id, "order.txt")

    events_captured = []

    def mock_publish(evt):
        events_captured.append((evt.payload.get("event_name"), f.read_text(encoding="utf-8")))

    mock_event_stream.publish = mock_publish

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=MagicMock(),
        validator=MagicMock(),
        workspace=temp_workspace,
        checkpoint_manager=cm,
        event_stream=mock_event_stream,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_order",
        execution_id="exec_order",
        proposed_decision=RecoveryDecision(action=RecoveryAction.ROLLBACK, rationale="Order test"),
        certainty_state=CertaintyState.CONFLICTING_PHYSICAL_STATE,
        rationale="Conflict",
    )

    res = orch.resolve_recovery_proposal(proposal, session_id="sess_order", checkpoint_id=ckpt_id)
    assert res.success is True

    # First emitted event must be ROLLBACK_STARTED when file was still 'modified'
    assert len(events_captured) >= 2
    first_event, first_file_state = events_captured[0]
    assert first_event == "ROLLBACK_STARTED"
    assert first_file_state == "modified"

    last_event, last_file_state = events_captured[-1]
    assert last_event == "ROLLBACK_COMPLETED"
    assert last_file_state == "init"
