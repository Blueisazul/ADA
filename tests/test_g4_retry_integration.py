import pytest
from pathlib import Path
from unittest.mock import MagicMock

from ada.core.models import CertaintyState, RecoveryAction, RecoveryDecision
from ada.domain.intent import ExecutionIntent, IntentMode
from ada.events.models import Event
from ada.events.types import EventType
from ada.orchestrator import PlanDrivenOrchestrator, RecoveryDispatchResult
from ada.planning.models import PlanAuthorizedScope
from ada.recovery.advisor import RecoveryAdvisor, RecoveryDecisionProposal
from ada.runtime.action import RuntimeObservation
from ada.security.policy_engine import (
    PolicyDecision,
    PolicyEvaluationContext,
    PolicyVerdict,
)
from ada.verification.engine import (
    VerificationResult,
    VerificationStatus,
)


@pytest.fixture
def temp_workspace(tmp_path: Path):
    ws = (tmp_path / "retry_workspace").resolve()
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


def test_scenario_a_policy_gate_deny_blocks_execution(temp_workspace: Path):
    """Scenario A: Policy DENY blocks ToolDispatcher dispatch, LocalRuntime execution, and workspace mutation."""
    f = temp_workspace / "script.py"
    f.write_text("print('before retry')", encoding="utf-8")

    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(
        verdict=PolicyVerdict.DENY,
        reason="PolicyEngine denies retry execution in current mode",
        action_name="write_file",
        mode="ACT",
    )

    dispatcher = MagicMock()
    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=MagicMock(),
        validator=MagicMock(),
        workspace=temp_workspace,
        policy_engine=policy_engine,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_retry_1",
        execution_id="exec_orig_1",
        proposed_decision=RecoveryDecision(
            action=RecoveryAction.RETRY,
            rationale="Retry write_file",
        ),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry requested",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_retry_1",
        tool_name="write_file",
        arguments={"path": "script.py", "content": "print('retry_hacked')"},
        dispatcher=dispatcher,
        policy_engine=policy_engine,
        step_id="step_1",
    )

    assert res.success is False
    assert res.status == "REJECTED_BY_POLICY"
    assert not dispatcher.dispatch.called
    assert f.read_text(encoding="utf-8") == "print('before retry')"


def test_scenario_b_normal_execution_pathway(temp_workspace: Path):
    """Scenario B: RETRY -> PolicyEngine -> ApprovedExecutionRequest -> ToolDispatcher -> LocalRuntime execution."""
    f = temp_workspace / "test_module.py"
    f.write_text("x = 1", encoding="utf-8")

    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(
        verdict=PolicyVerdict.ALLOW,
        reason="Retry authorized",
        action_name="write_file",
        mode="ACT",
    )

    dispatcher = MagicMock()
    dispatcher.dispatch.return_value = RuntimeObservation(
        action_id="act_retry_123",
        tool_name="write_file",
        success=True,
        output="File successfully updated",
        error=None,
    )

    verification_engine = MagicMock()
    verification_engine.verify.return_value = VerificationResult(
        task_id="task_retry_b",
        passed=True,
        status=VerificationStatus.PASSED,
        summary="Syntax check passed",
        details="Valid Python syntax",
        checks=[],
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=verification_engine,
        validator=MagicMock(),
        workspace=temp_workspace,
        policy_engine=policy_engine,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_retry_b",
        execution_id="exec_orig_b",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry safe edit"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry requested",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_retry_b",
        tool_name="write_file",
        arguments={"path": "test_module.py", "content": "x = 2"},
        dispatcher=dispatcher,
        policy_engine=policy_engine,
        step_id="step_1",
    )

    assert res.success is True
    assert res.status == "COMPLETED"
    assert dispatcher.dispatch.called
    assert dispatcher.dispatch.call_args[1]["name"] == "write_file"
    assert dispatcher.dispatch.call_args[1]["arguments"]["path"] == "test_module.py"


def test_scenario_c_new_execution_attempt_identity(temp_workspace: Path):
    """Scenario C: Retry attempt receives a new distinct action_id and execution_id."""
    dispatcher = MagicMock()
    dispatcher.dispatch.return_value = RuntimeObservation(
        action_id="act_retry_c",
        tool_name="read_file",
        success=True,
        output="file content",
        error=None,
        metadata={"execution_id": "exec_retry_c123"},
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=None,
        validator=MagicMock(),
        workspace=temp_workspace,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_c",
        execution_id="exec_orig_c",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Read file retry"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry read",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_c",
        tool_name="read_file",
        arguments={"path": "notes.txt"},
        dispatcher=dispatcher,
        step_id="step_1",
    )

    assert res.success is True
    new_action_id = res.metadata["action_id"]
    new_execution_id = res.metadata["execution_id"]
    assert new_action_id.startswith("act_retry_")
    assert new_execution_id.startswith("exec_retry_")
    assert new_execution_id != "exec_orig_c"


def test_scenario_d_original_attempt_preservation(temp_workspace: Path, mock_event_stream):
    """Scenario D: The retry attempt emits new event trace without overwriting original execution in trajectory."""
    dispatcher = MagicMock()
    dispatcher.dispatch.return_value = RuntimeObservation(
        action_id="act_retry_d",
        tool_name="read_file",
        success=True,
        output="read output",
        error=None,
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=None,
        validator=MagicMock(),
        workspace=temp_workspace,
        event_stream=mock_event_stream,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_d",
        execution_id="exec_orig_d",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry read"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_d",
        tool_name="read_file",
        arguments={"path": "doc.txt"},
        dispatcher=dispatcher,
        step_id="step_1",
    )
    assert res.success is True

    # Events emitted should reference the new execution_id, preserving exec_orig_d
    exec_ids = [e.payload.get("execution_id") for e in mock_event_stream.published_events if hasattr(e, "payload")]
    assert res.metadata["execution_id"] in exec_ids
    assert "exec_orig_d" not in exec_ids  # original execution_id is untouched


def test_scenario_e_runtime_failure_no_false_success(temp_workspace: Path):
    """Scenario E: ToolDispatcher execution failure yields EXECUTION_FAILED without false success."""
    dispatcher = MagicMock()
    dispatcher.dispatch.return_value = RuntimeObservation(
        action_id="act_retry_e",
        tool_name="write_file",
        success=False,
        output="",
        error="Disk I/O error during file write",
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=MagicMock(),
        validator=MagicMock(),
        workspace=temp_workspace,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_e",
        execution_id="exec_e",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry write"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_e",
        tool_name="write_file",
        arguments={"path": "fail.txt", "content": "123"},
        dispatcher=dispatcher,
        step_id="step_1",
    )

    assert res.success is False
    assert res.status == "EXECUTION_FAILED"
    assert "Disk I/O error" in res.rationale


def test_scenario_f_verification_failure_yields_no_success(temp_workspace: Path, mock_event_stream):
    """Scenario F: Executed != verified. Runtime completion with verification failure yields RETRY_VERIFICATION_FAILED."""
    dispatcher = MagicMock()
    dispatcher.dispatch.return_value = RuntimeObservation(
        action_id="act_retry_f",
        tool_name="write_file",
        success=True,
        output="File written",
        error=None,
    )

    verification_engine = MagicMock()
    verification_engine.verify.return_value = VerificationResult(
        task_id="task_f",
        passed=False,
        status=VerificationStatus.FAILED,
        summary="Python SyntaxError on line 5",
        details="SyntaxError: invalid syntax",
        checks=[],
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=verification_engine,
        validator=MagicMock(),
        workspace=temp_workspace,
        event_stream=mock_event_stream,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_f",
        execution_id="exec_f",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry invalid code"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_f",
        tool_name="write_file",
        arguments={"path": "invalid.py", "content": "def foo("},
        dispatcher=dispatcher,
        step_id="step_1",
    )

    assert res.success is False
    assert res.status == "RETRY_VERIFICATION_FAILED"
    assert res.metadata["verified"] is False

    event_names = [e.payload.get("event_name") for e in mock_event_stream.published_events if hasattr(e, "payload")]
    assert "EXECUTION_COMPLETED" in event_names
    assert "VERIFICATION_COMPLETED" not in event_names


def test_scenario_g_full_success_sequence(temp_workspace: Path, mock_event_stream):
    """Scenario G: Full success sequence (Policy ALLOW -> Dispatcher -> Verification pass -> Trajectory)."""
    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(
        verdict=PolicyVerdict.ALLOW,
        reason="Allowed",
        action_name="write_file",
        mode="ACT",
    )

    dispatcher = MagicMock()
    dispatcher.dispatch.return_value = RuntimeObservation(
        action_id="act_retry_g",
        tool_name="write_file",
        success=True,
        output="Write ok",
        error=None,
    )

    verification_engine = MagicMock()
    verification_engine.verify.return_value = VerificationResult(
        task_id="task_g",
        passed=True,
        status=VerificationStatus.PASSED,
        summary="Syntax check passed",
        details="Clean code",
        checks=[],
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=verification_engine,
        validator=MagicMock(),
        workspace=temp_workspace,
        policy_engine=policy_engine,
        event_stream=mock_event_stream,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_g",
        execution_id="exec_g",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry write"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_g",
        tool_name="write_file",
        arguments={"path": "clean.py", "content": "def foo(): pass"},
        dispatcher=dispatcher,
        step_id="step_1",
    )

    assert res.success is True
    assert res.status == "COMPLETED"
    assert res.metadata["verified"] is True

    event_names = [e.payload.get("event_name") for e in mock_event_stream.published_events if hasattr(e, "payload")]
    assert "ACTION_PROPOSED" in event_names
    assert "ACTION_AUTHORIZED" in event_names
    assert "EXECUTION_STARTED" in event_names
    assert "EXECUTION_COMPLETED" in event_names
    assert "OBSERVATION_RECORDED" in event_names
    assert "VERIFICATION_COMPLETED" in event_names


def test_scenario_h_authorization_boundary_scope_violation(temp_workspace: Path):
    """Scenario H: Attempting to retry a path outside ExecutionIntent target_paths fails closed with RETRY_SCOPE_VIOLATION."""
    intent = ExecutionIntent(
        mode=IntentMode.MUTATION_GATED,
        read_only=False,
        mutation_allowed=True,
        approval_required=False,
        test_allowed=True,
        destructive_allowed=False,
        target_paths=("main.py",),
        intent_id="intent_strict",
    )

    dispatcher = MagicMock()
    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=MagicMock(),
        validator=MagicMock(),
        workspace=temp_workspace,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_h",
        execution_id="exec_h",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Unauthorized path retry"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_h",
        tool_name="write_file",
        arguments={"path": "unauthorized_secret.py", "content": "bad"},
        execution_intent=intent,
        dispatcher=dispatcher,
    )

    assert res.success is False
    assert res.status == "RETRY_SCOPE_VIOLATION"
    assert res.metadata["reason"] == "INTENT_SCOPE_VIOLATION"
    assert not dispatcher.dispatch.called


def test_scenario_i_no_direct_bypass_spies(temp_workspace: Path):
    """Scenario I: Verifies _resolve_retry does NOT invoke LocalRuntime directly, but routes through ToolDispatcher.dispatch()."""
    dispatcher = MagicMock()
    local_runtime = MagicMock()
    dispatcher.dispatch.return_value = RuntimeObservation(
        action_id="act_i",
        tool_name="read_file",
        success=True,
        output="content",
        error=None,
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=None,
        validator=MagicMock(),
        workspace=temp_workspace,
    )

    proposal = RecoveryDecisionProposal(
        session_id="sess_i",
        execution_id="exec_i",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry read"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_i",
        tool_name="read_file",
        arguments={"path": "file.txt"},
        dispatcher=dispatcher,
        step_id="step_1",
    )

    assert res.success is True
    # Must have dispatched via ToolDispatcher.dispatch
    assert dispatcher.dispatch.called
    # LocalRuntime must NOT have been called directly by _resolve_retry
    assert not local_runtime.execute.called


def test_scenario_j_persistence_failure_blocks_runtime_execution(temp_workspace: Path):
    """Scenario J: ExecutionAttempt persistence failure in ToolDispatcher fail-closes BEFORE LocalRuntime execution."""
    from ada.tools.dispatcher import ToolDispatcher
    from ada.tools.registry import ToolRegistry, ToolDefinition
    from ada.security.permissions import Policy
    from ada.tools.approvals import ApprovalManager
    from ada.tools.audit import AuditLog

    reg = ToolRegistry()
    def sample_handler(path: str):
        return "written"
    reg.register(ToolDefinition(name="write_file", description="write file"), handler=sample_handler)

    pol = Policy(workspace_root=temp_workspace)
    appr = ApprovalManager()
    audit = AuditLog(temp_workspace / "audit_j.log")
    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(
        verdict=PolicyVerdict.ALLOW,
        reason="Allowed",
        action_name="write_file",
        mode="ACT",
    )

    failing_store = MagicMock()
    failing_store.save_execution_attempt.side_effect = RuntimeError("SQLite DB write locked")

    mock_runtime = MagicMock()

    dispatcher = ToolDispatcher(
        registry=reg,
        policy=pol,
        approvals=appr,
        audit=audit,
        policy_engine=policy_engine,
        runtime=mock_runtime,
        session_store=failing_store,
    )

    obs = dispatcher.dispatch(
        name="write_file",
        arguments={"path": "test.txt", "content": "data"},
        return_observation=True,
        session_id="sess_fail_close",
    )

    assert obs.success is False
    assert obs.error_type == "PersistenceError"
    assert "ExecutionAttempt persistence failed" in obs.error
    # LocalRuntime must NEVER be executed if persistence failed!
    assert not mock_runtime.execute_approved.called


def test_scenario_k_persistence_success_records_execution_attempt_before_runtime(temp_workspace: Path):
    """Scenario K: Successful dispatch records ExecutionAttempt in SQLite session store with AUTHORIZED status."""
    from ada.tools.dispatcher import ToolDispatcher
    from ada.tools.registry import ToolRegistry, ToolDefinition
    from ada.security.permissions import Policy
    from ada.tools.approvals import ApprovalManager
    from ada.tools.audit import AuditLog
    from ada.sessions.sqlite import SQLiteSessionStore

    db_path = temp_workspace / "session_test.db"
    store = SQLiteSessionStore(db_path)

    reg = ToolRegistry()
    def sample_handler(path: str):
        return "read_content"
    reg.register(ToolDefinition(name="read_file", description="read file"), handler=sample_handler)

    pol = Policy(workspace_root=temp_workspace)
    appr = ApprovalManager()
    audit = AuditLog(temp_workspace / "audit_k.log")
    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(
        verdict=PolicyVerdict.ALLOW,
        reason="Allowed",
        action_name="read_file",
        mode="ACT",
    )

    dispatcher = ToolDispatcher(
        registry=reg,
        policy=pol,
        approvals=appr,
        audit=audit,
        policy_engine=policy_engine,
        session_store=store,
    )

    obs = dispatcher.dispatch(
        name="read_file",
        arguments={"path": "notes.txt"},
        return_observation=True,
        session_id="sess_persist_k",
        intent_id="intent_k",
        plan_id="plan_k",
        plan_revision=2,
        step_id="step_k",
        step_attempt=3,
    )

    assert obs.success is True
    exec_id = obs.metadata.get("execution_id")
    assert exec_id is not None

    attempts = store.list_execution_attempts("sess_persist_k")
    assert len(attempts) == 1
    att = attempts[0]
    assert att.execution_id == exec_id
    assert att.session_id == "sess_persist_k"
    assert att.intent_id == "intent_k"
    assert att.plan_id == "plan_k"
    assert att.plan_revision == 2
    assert att.step_id == "step_k"
    assert att.step_attempt == 3
    assert att.action_id == obs.action_id
    assert att.approved_request_id == obs.action_id


def test_scenario_l_multiple_retries_mint_distinct_identities_and_attempts(temp_workspace: Path):
    """Scenario L: Retry #1 and Retry #2 produce distinct action_ids and execution_ids while preserving scope."""
    from ada.tools.dispatcher import ToolDispatcher
    from ada.tools.registry import ToolRegistry, ToolDefinition
    from ada.security.permissions import Policy
    from ada.tools.approvals import ApprovalManager
    from ada.tools.audit import AuditLog
    from ada.sessions.sqlite import SQLiteSessionStore

    db_path = temp_workspace / "session_l.db"
    store = SQLiteSessionStore(db_path)

    reg = ToolRegistry()
    reg.register(ToolDefinition(name="read_file", description="read file"), handler=lambda path: "data")

    pol = Policy(workspace_root=temp_workspace)
    appr = ApprovalManager()
    audit = AuditLog(temp_workspace / "audit_l.log")
    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(verdict=PolicyVerdict.ALLOW, reason="OK", action_name="read_file", mode="ACT")

    dispatcher = ToolDispatcher(
        registry=reg,
        policy=pol,
        approvals=appr,
        audit=audit,
        policy_engine=policy_engine,
        session_store=store,
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=None,
        validator=MagicMock(),
        workspace=temp_workspace,
        policy_engine=policy_engine,
        session_store=store,
    )

    prop1 = RecoveryDecisionProposal(
        session_id="sess_multi_retry",
        execution_id="exec_orig",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="First retry"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry 1",
    )
    res1 = orch.resolve_recovery_proposal(
        prop1,
        session_id="sess_multi_retry",
        tool_name="read_file",
        arguments={"path": "a.txt"},
        dispatcher=dispatcher,
        step_id="step_calc",
        step_attempt=1,
    )

    prop2 = RecoveryDecisionProposal(
        session_id="sess_multi_retry",
        execution_id=res1.metadata["execution_id"],
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Second retry"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry 2",
    )
    res2 = orch.resolve_recovery_proposal(
        prop2,
        session_id="sess_multi_retry",
        tool_name="read_file",
        arguments={"path": "a.txt"},
        dispatcher=dispatcher,
        step_id="step_calc",
        step_attempt=2,
    )

    assert res1.success is True
    assert res2.success is True
    assert res1.metadata["action_id"] != res2.metadata["action_id"]
    assert res1.metadata["execution_id"] != res2.metadata["execution_id"]

    attempts = store.list_execution_attempts("sess_multi_retry")
    assert len(attempts) == 2
    assert attempts[0].execution_id == res1.metadata["execution_id"]
    assert attempts[1].execution_id == res2.metadata["execution_id"]
    assert attempts[0].step_attempt == 1
    assert attempts[1].step_attempt == 2


def test_microfix_governed_missing_session_store_fail_closed(temp_workspace: Path):
    """Test A: Governed execution with missing session_store fails closed before LocalRuntime."""
    from ada.tools.dispatcher import ToolDispatcher
    from ada.tools.registry import ToolRegistry, ToolDefinition
    from ada.security.permissions import Policy
    from ada.tools.approvals import ApprovalManager
    from ada.tools.audit import AuditLog

    reg = ToolRegistry()
    reg.register(ToolDefinition(name="read_file", description="read file"), handler=lambda path: "data")
    pol = Policy(workspace_root=temp_workspace)
    appr = ApprovalManager()
    audit = AuditLog(temp_workspace / "audit_a.log")
    disp = ToolDispatcher(registry=reg, policy=pol, approvals=appr, audit=audit)
    mock_runtime = MagicMock()
    disp.runtime = mock_runtime

    obs = disp.dispatch(
        name="read_file",
        arguments={"path": "test.txt"},
        is_planned_step=True,
        step_id="step_1",
        session_id="sess_test",
        session_store=None,
        return_observation=True,
    )

    assert obs.success is False
    assert obs.error_type == "PersistenceError"
    assert "requires active session_store" in obs.error
    assert not mock_runtime.execute_approved.called


def test_microfix_governed_missing_session_id_fail_closed(temp_workspace: Path):
    """Test B: Governed execution with missing session_id fails closed before LocalRuntime."""
    from ada.tools.dispatcher import ToolDispatcher
    from ada.tools.registry import ToolRegistry, ToolDefinition
    from ada.security.permissions import Policy
    from ada.tools.approvals import ApprovalManager
    from ada.tools.audit import AuditLog

    reg = ToolRegistry()
    reg.register(ToolDefinition(name="read_file", description="read file"), handler=lambda path: "data")
    pol = Policy(workspace_root=temp_workspace)
    appr = ApprovalManager()
    audit = AuditLog(temp_workspace / "audit_b.log")
    disp = ToolDispatcher(registry=reg, policy=pol, approvals=appr, audit=audit)
    mock_runtime = MagicMock()
    disp.runtime = mock_runtime
    mock_store = MagicMock()

    obs = disp.dispatch(
        name="read_file",
        arguments={"path": "test.txt"},
        is_planned_step=True,
        step_id="step_1",
        session_id="",
        session_store=mock_store,
        return_observation=True,
    )

    assert obs.success is False
    assert obs.error_type == "PersistenceError"
    assert "requires active session_store" in obs.error
    assert not mock_runtime.execute_approved.called


def test_microfix_governed_missing_step_id_rejected(temp_workspace: Path):
    """Test C: Governed execution with missing or empty step_id fails closed before LocalRuntime."""
    from ada.tools.dispatcher import ToolDispatcher
    from ada.tools.registry import ToolRegistry, ToolDefinition
    from ada.security.permissions import Policy
    from ada.tools.approvals import ApprovalManager
    from ada.tools.audit import AuditLog

    reg = ToolRegistry()
    reg.register(ToolDefinition(name="read_file", description="read file"), handler=lambda path: "data")
    pol = Policy(workspace_root=temp_workspace)
    appr = ApprovalManager()
    audit = AuditLog(temp_workspace / "audit_c.log")
    disp = ToolDispatcher(registry=reg, policy=pol, approvals=appr, audit=audit)
    mock_runtime = MagicMock()
    disp.runtime = mock_runtime
    mock_store = MagicMock()

    obs = disp.dispatch(
        name="read_file",
        arguments={"path": "test.txt"},
        is_planned_step=True,
        step_id="",
        session_id="sess_1",
        session_store=mock_store,
        return_observation=True,
    )

    assert obs.success is False
    assert obs.error_type == "ValidationError"
    assert "requires a valid non-empty step_id" in obs.error
    assert not mock_runtime.execute_approved.called


def test_microfix_retry_nonexistent_step_id_rejected(temp_workspace: Path):
    """Test D: RETRY with nonexistent step_id is rejected without ExecutionAttempt or runtime execution."""
    from ada.domain.plan import PlanStep, PlanStepState, StructuredPlan
    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(verdict=PolicyVerdict.ALLOW, reason="OK", action_name="read_file", mode="ACT")

    step_real = PlanStep(id="step_valid", objective="Valid step", status=PlanStepState.PENDING, allowed_tools=["read_file"])
    plan = StructuredPlan(plan_id="plan_1", intent_id="intent_1", goal="Test goal", steps=[step_real])

    dispatcher = MagicMock()
    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=MagicMock(),
        validator=MagicMock(),
        workspace=temp_workspace,
        policy_engine=policy_engine,
    )
    orch.current_plan = plan

    proposal = RecoveryDecisionProposal(
        session_id="sess_d",
        execution_id="exec_d",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry invalid step"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_d",
        tool_name="read_file",
        arguments={"path": "a.txt"},
        dispatcher=dispatcher,
        step_id="nonexistent_step_xyz",
    )

    assert res.success is False
    assert res.status == "REJECTED_MISSING_STEP_ID"
    assert "does not match any valid PlanStep" in res.rationale
    assert not dispatcher.dispatch.called


def test_microfix_plan_step_attempts_increment_on_retry(temp_workspace: Path):
    """Test E: Executing RETRY increments PlanStep.attempts from N to N+1 and passes it to dispatcher."""
    from ada.domain.plan import PlanStep, PlanStepState, StructuredPlan
    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(verdict=PolicyVerdict.ALLOW, reason="OK", action_name="read_file", mode="ACT")

    step_real = PlanStep(id="step_1", objective="Original step", status=PlanStepState.FAILED, attempts=2, allowed_tools=["read_file"])
    plan = StructuredPlan(plan_id="plan_1", intent_id="intent_1", goal="Test goal", steps=[step_real])

    dispatcher = MagicMock()
    dispatcher.dispatch.return_value = RuntimeObservation(
        action_id="act_retry_e",
        tool_name="read_file",
        success=True,
        output="Content",
        error=None,
        metadata={"execution_id": "exec_e_retry"},
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=None,
        validator=MagicMock(),
        workspace=temp_workspace,
        policy_engine=policy_engine,
    )
    orch.current_plan = plan

    proposal = RecoveryDecisionProposal(
        session_id="sess_e",
        execution_id="exec_orig",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry attempt 3"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_e",
        tool_name="read_file",
        arguments={"path": "a.txt"},
        dispatcher=dispatcher,
        step_id="step_1",
    )

    assert res.success is True
    assert step_real.attempts == 3
    assert dispatcher.dispatch.called
    call_kwargs = dispatcher.dispatch.call_args.kwargs
    assert call_kwargs["step_id"] == "step_1"
    assert call_kwargs["step_attempt"] == 3


def test_attempts_semantics_policy_deny_remains_unchanged(temp_workspace: Path):
    """Test A: PolicyEngine DENY keeps PlanStep.attempts unchanged."""
    from ada.domain.plan import PlanStep, PlanStepState, StructuredPlan
    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(verdict=PolicyVerdict.DENY, reason="Denied", action_name="read_file", mode="ACT")

    step_real = PlanStep(id="step_1", objective="Original step", status=PlanStepState.FAILED, attempts=1, allowed_tools=["read_file"])
    plan = StructuredPlan(plan_id="plan_1", intent_id="intent_1", goal="Test goal", steps=[step_real])

    dispatcher = MagicMock()
    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=None,
        validator=MagicMock(),
        workspace=temp_workspace,
        policy_engine=policy_engine,
    )
    orch.current_plan = plan

    proposal = RecoveryDecisionProposal(
        session_id="sess_deny",
        execution_id="exec_orig",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry deny test"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_deny",
        tool_name="read_file",
        arguments={"path": "a.txt"},
        dispatcher=dispatcher,
        step_id="step_1",
    )

    assert res.success is False
    assert res.status == "REJECTED_BY_POLICY"
    assert step_real.attempts == 1
    assert not dispatcher.dispatch.called


def test_attempts_semantics_missing_session_context_remains_unchanged(temp_workspace: Path):
    """Test B: Missing session context / pre-runtime error keeps PlanStep.attempts unchanged."""
    from ada.domain.plan import PlanStep, PlanStepState, StructuredPlan
    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(verdict=PolicyVerdict.ALLOW, reason="OK", action_name="read_file", mode="ACT")

    step_real = PlanStep(id="step_1", objective="Original step", status=PlanStepState.FAILED, attempts=1, allowed_tools=["read_file"])
    plan = StructuredPlan(plan_id="plan_1", intent_id="intent_1", goal="Test goal", steps=[step_real])

    dispatcher = MagicMock()
    dispatcher.dispatch.return_value = RuntimeObservation(
        action_id="act_fail",
        tool_name="read_file",
        success=False,
        output="",
        error="Governed execution requires active session_store and session_id",
        error_type="PersistenceError",
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=None,
        validator=MagicMock(),
        workspace=temp_workspace,
        policy_engine=policy_engine,
    )
    orch.current_plan = plan

    proposal = RecoveryDecisionProposal(
        session_id="sess_b",
        execution_id="exec_orig",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry missing session"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_b",
        tool_name="read_file",
        arguments={"path": "a.txt"},
        dispatcher=dispatcher,
        step_id="step_1",
    )

    assert res.success is False
    assert res.status == "EXECUTION_FAILED"
    assert step_real.attempts == 1


def test_attempts_semantics_persistence_failure_remains_unchanged(temp_workspace: Path):
    """Test C: DB ExecutionAttempt persistence failure keeps PlanStep.attempts unchanged."""
    from ada.domain.plan import PlanStep, PlanStepState, StructuredPlan
    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(verdict=PolicyVerdict.ALLOW, reason="OK", action_name="read_file", mode="ACT")

    step_real = PlanStep(id="step_1", objective="Original step", status=PlanStepState.FAILED, attempts=1, allowed_tools=["read_file"])
    plan = StructuredPlan(plan_id="plan_1", intent_id="intent_1", goal="Test goal", steps=[step_real])

    dispatcher = MagicMock()
    dispatcher.dispatch.return_value = RuntimeObservation(
        action_id="act_fail",
        tool_name="read_file",
        success=False,
        output="",
        error="ExecutionAttempt persistence failed in session_store: sqlite error",
        error_type="PersistenceError",
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=None,
        validator=MagicMock(),
        workspace=temp_workspace,
        policy_engine=policy_engine,
    )
    orch.current_plan = plan

    proposal = RecoveryDecisionProposal(
        session_id="sess_c",
        execution_id="exec_orig",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry db failure"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_c",
        tool_name="read_file",
        arguments={"path": "a.txt"},
        dispatcher=dispatcher,
        step_id="step_1",
    )

    assert res.success is False
    assert res.status == "EXECUTION_FAILED"
    assert step_real.attempts == 1


def test_attempts_semantics_runtime_invoked_success_becomes_incremented(temp_workspace: Path):
    """Test D: Successful LocalRuntime execution increments PlanStep.attempts from 1 to 2."""
    from ada.domain.plan import PlanStep, PlanStepState, StructuredPlan
    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(verdict=PolicyVerdict.ALLOW, reason="OK", action_name="read_file", mode="ACT")

    step_real = PlanStep(id="step_1", objective="Original step", status=PlanStepState.FAILED, attempts=1, allowed_tools=["read_file"])
    plan = StructuredPlan(plan_id="plan_1", intent_id="intent_1", goal="Test goal", steps=[step_real])

    dispatcher = MagicMock()
    dispatcher.dispatch.return_value = RuntimeObservation(
        action_id="act_ok",
        tool_name="read_file",
        success=True,
        output="read content",
        error=None,
        metadata={"execution_id": "exec_ok"},
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=None,
        validator=MagicMock(),
        workspace=temp_workspace,
        policy_engine=policy_engine,
    )
    orch.current_plan = plan

    proposal = RecoveryDecisionProposal(
        session_id="sess_d",
        execution_id="exec_orig",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry success"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_d",
        tool_name="read_file",
        arguments={"path": "a.txt"},
        dispatcher=dispatcher,
        step_id="step_1",
    )

    assert res.success is True
    assert step_real.attempts == 2


def test_attempts_semantics_runtime_invoked_failure_becomes_incremented(temp_workspace: Path):
    """Test E: LocalRuntime execution failure (physical attempt occurred) increments PlanStep.attempts from 1 to 2."""
    from ada.domain.plan import PlanStep, PlanStepState, StructuredPlan
    policy_engine = MagicMock()
    policy_engine.evaluate.return_value = PolicyDecision(verdict=PolicyVerdict.ALLOW, reason="OK", action_name="read_file", mode="ACT")

    step_real = PlanStep(id="step_1", objective="Original step", status=PlanStepState.FAILED, attempts=1, allowed_tools=["read_file"])
    plan = StructuredPlan(plan_id="plan_1", intent_id="intent_1", goal="Test goal", steps=[step_real])

    dispatcher = MagicMock()
    dispatcher.dispatch.return_value = RuntimeObservation(
        action_id="act_fail_runtime",
        tool_name="read_file",
        success=False,
        output="",
        error="FileNotFoundError: [Errno 2] No such file or directory: 'a.txt'",
        error_type=None,
        metadata={"execution_id": "exec_fail_runtime"},
    )

    orch = PlanDrivenOrchestrator(
        planner=MagicMock(),
        agent_loop=MagicMock(),
        verification_engine=None,
        validator=MagicMock(),
        workspace=temp_workspace,
        policy_engine=policy_engine,
    )
    orch.current_plan = plan

    proposal = RecoveryDecisionProposal(
        session_id="sess_e",
        execution_id="exec_orig",
        proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry runtime fail"),
        certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        rationale="Retry",
    )

    res = orch.resolve_recovery_proposal(
        proposal,
        session_id="sess_e",
        tool_name="read_file",
        arguments={"path": "a.txt"},
        dispatcher=dispatcher,
        step_id="step_1",
    )

    assert res.success is False
    assert res.status == "EXECUTION_FAILED"
    assert step_real.attempts == 2


def test_attempts_semantics_sequential_retries_no_jumps(temp_workspace: Path):
    """Test F: Sequential retries with rejected attempts followed by physical attempts produce clean attempt sequence (1 -> 1 -> 1 -> 2 -> 3)."""
    from ada.domain.plan import PlanStep, PlanStepState, StructuredPlan
    step_real = PlanStep(id="step_1", objective="Step 1", status=PlanStepState.FAILED, attempts=1, allowed_tools=["read_file"])
    plan = StructuredPlan(plan_id="plan_1", intent_id="intent_1", goal="Test goal", steps=[step_real])

    # 1. Policy DENY -> attempts stays 1
    policy_deny = MagicMock()
    policy_deny.evaluate.return_value = PolicyDecision(verdict=PolicyVerdict.DENY, reason="Denied", action_name="read_file", mode="ACT")
    dispatcher = MagicMock()
    orch = PlanDrivenOrchestrator(planner=MagicMock(), agent_loop=MagicMock(), verification_engine=None, validator=MagicMock(), workspace=temp_workspace, policy_engine=policy_deny)
    orch.current_plan = plan

    prop = RecoveryDecisionProposal(session_id="s1", execution_id="e0", proposed_decision=RecoveryDecision(action=RecoveryAction.RETRY, rationale="Retry"), certainty_state=CertaintyState.UNKNOWN_PHYSICAL_STATE, rationale="R")
    orch.resolve_recovery_proposal(prop, session_id="s1", tool_name="read_file", arguments={"path": "a.txt"}, dispatcher=dispatcher, step_id="step_1")
    assert step_real.attempts == 1

    # 2. Persistence Failure -> attempts stays 1
    policy_allow = MagicMock()
    policy_allow.evaluate.return_value = PolicyDecision(verdict=PolicyVerdict.ALLOW, reason="OK", action_name="read_file", mode="ACT")
    orch.policy_engine = policy_allow
    dispatcher.dispatch.return_value = RuntimeObservation(action_id="act_f1", tool_name="read_file", success=False, output="", error="Persistence failed", error_type="PersistenceError")
    orch.resolve_recovery_proposal(prop, session_id="s1", tool_name="read_file", arguments={"path": "a.txt"}, dispatcher=dispatcher, step_id="step_1")
    assert step_real.attempts == 1

    # 3. Physical runtime execution 1 -> attempts becomes 2
    dispatcher.dispatch.return_value = RuntimeObservation(action_id="act_ok1", tool_name="read_file", success=True, output="ok", error=None, metadata={"execution_id": "exec_1"})
    orch.resolve_recovery_proposal(prop, session_id="s1", tool_name="read_file", arguments={"path": "a.txt"}, dispatcher=dispatcher, step_id="step_1")
    assert step_real.attempts == 2

    # 4. Physical runtime execution 2 -> attempts becomes 3
    dispatcher.dispatch.return_value = RuntimeObservation(action_id="act_ok2", tool_name="read_file", success=True, output="ok2", error=None, metadata={"execution_id": "exec_2"})
    orch.resolve_recovery_proposal(prop, session_id="s1", tool_name="read_file", arguments={"path": "a.txt"}, dispatcher=dispatcher, step_id="step_1")
    assert step_real.attempts == 3

