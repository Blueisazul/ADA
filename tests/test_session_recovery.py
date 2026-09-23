"""
A.2.3-B.3 — Session Authorization Recovery Tests (T1 - T16).
Verifies the secure recovery of persisted sessions:
SQLite -> SessionState -> Structural/Identity Validation -> Workspace Eligibility -> Fresh Authorization -> Fresh Approval -> Execution.
"""

from pathlib import Path
import tempfile
import pytest

from ada.core.controller import HostController
from ada.domain.intent import ExecutionIntent
from ada.domain.plan import AuthorizedPlanScope
from ada.planning.models import PlanState, PlanStep, StructuredPlan
from ada.sessions.models import Session
from ada.sessions.sqlite import SQLiteSessionStore


def create_test_intent_and_plan(
    intent_id: str = "intent_100",
    plan_id: str = "plan_100",
    revision: int = 1,
    state: PlanState = PlanState.VALIDATED,
    steps: list = None,
) -> tuple[ExecutionIntent, StructuredPlan]:
    intent = ExecutionIntent.mutation_gated(
        target_paths=("src/test.py",),
        intent_id=intent_id,
    )
    if steps is None:
        steps = [
            PlanStep(
                id="s1",
                objective="Read files",
                allowed_tools=["read_files"],
                affected_paths=["src/test.py"],
                verification_criteria=["File read"],
            )
        ]
    plan = StructuredPlan(
        plan_id=plan_id,
        intent_id=intent_id,
        goal="Test recovery objective",
        revision=revision,
        steps=steps,
        state=state,
        metadata={"execution_intent": intent.to_dict()},
    )
    return intent, plan


def test_t1_legacy_session_loads_without_scope():
    """T1: Legacy session loads without scope."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        session = Session(session_id="legacy_1", messages=[{"role": "user", "content": "hello"}], workspace_path=str(tmp_path))
        store.save(session)

        controller = HostController(workspace_path=tmp_path, session_store=store)
        res_state = controller.start_session(session_id="legacy_1")

        assert res_state.session_id == "legacy_1"
        assert len(res_state.messages) == 1
        assert getattr(controller.orchestrator, "active_scope", None) is None


def test_t2_missing_execution_intent_fails_closed():
    """T2: Missing execution intent fails closed."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        _, plan = create_test_intent_and_plan()
        session = Session(session_id="no_intent_1", messages=[], workspace_path=str(tmp_path))
        session.state.active_plan = plan
        session.state.execution_intent = None
        store.save(session)

        controller = HostController(workspace_path=tmp_path, session_store=store)
        res_state = controller.start_session(session_id="no_intent_1")

        recovered_plan = res_state.active_plan
        assert recovered_plan is not None
        assert recovered_plan.state == PlanState.FAILED
        assert recovered_plan.metadata.get("cancellation_reason") == "MISSING_EXECUTION_INTENT"
        assert getattr(controller.orchestrator, "active_scope", None) is None


def test_t3_identity_mismatch_fails_closed():
    """T3: Identity mismatch fails closed."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        intent, plan = create_test_intent_and_plan(intent_id="intent_A")
        plan.intent_id = "intent_B"  # Mismatch!
        session = Session(session_id="mismatch_1", messages=[], workspace_path=str(tmp_path))
        session.state.active_plan = plan
        session.state.execution_intent = intent
        store.save(session)

        controller = HostController(workspace_path=tmp_path, session_store=store)
        res_state = controller.start_session(session_id="mismatch_1")

        recovered_plan = res_state.active_plan
        assert recovered_plan is not None
        assert recovered_plan.state == PlanState.FAILED
        assert recovered_plan.metadata.get("cancellation_reason") == "IDENTITY_MISMATCH"
        assert getattr(controller.orchestrator, "active_scope", None) is None


def test_t4_terminal_completed_loads_without_scope():
    """T4: Terminal COMPLETED loads without scope."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        intent, plan = create_test_intent_and_plan(state=PlanState.COMPLETED)
        session = Session(session_id="term_comp", messages=[], workspace_path=str(tmp_path))
        session.state.active_plan = plan
        session.state.execution_intent = intent
        store.save(session)

        controller = HostController(workspace_path=tmp_path, session_store=store)
        res_state = controller.start_session(session_id="term_comp")

        assert res_state.active_plan.state == PlanState.COMPLETED
        assert getattr(controller.orchestrator, "active_scope", None) is None


def test_t5_terminal_failed_loads_without_scope():
    """T5: Terminal FAILED loads without scope."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        intent, plan = create_test_intent_and_plan(state=PlanState.FAILED)
        session = Session(session_id="term_failed", messages=[], workspace_path=str(tmp_path))
        session.state.active_plan = plan
        session.state.execution_intent = intent
        store.save(session)

        controller = HostController(workspace_path=tmp_path, session_store=store)
        res_state = controller.start_session(session_id="term_failed")

        assert res_state.active_plan.state == PlanState.FAILED
        assert getattr(controller.orchestrator, "active_scope", None) is None


def test_t6_terminal_cancelled_loads_without_scope():
    """T6: Terminal CANCELLED loads without scope."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        intent, plan = create_test_intent_and_plan(state=PlanState.CANCELLED)
        session = Session(session_id="term_cancelled", messages=[], workspace_path=str(tmp_path))
        session.state.active_plan = plan
        session.state.execution_intent = intent
        store.save(session)

        controller = HostController(workspace_path=tmp_path, session_store=store)
        res_state = controller.start_session(session_id="term_cancelled")

        assert res_state.active_plan.state == PlanState.CANCELLED
        assert getattr(controller.orchestrator, "active_scope", None) is None


def test_t7_running_at_shutdown_becomes_failed():
    """T7: RUNNING at shutdown becomes FAILED with PROCESS_INTERRUPTED_AT_SHUTDOWN and does not resume."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        intent, plan = create_test_intent_and_plan(state=PlanState.RUNNING)
        session = Session(session_id="interrupted_running", messages=[], workspace_path=str(tmp_path))
        session.state.active_plan = plan
        session.state.execution_intent = intent
        store.save(session)

        controller = HostController(workspace_path=tmp_path, session_store=store)
        res_state = controller.start_session(session_id="interrupted_running")

        assert res_state.active_plan.state == PlanState.FAILED
        assert res_state.active_plan.metadata.get("cancellation_reason") == "PROCESS_INTERRUPTED_AT_SHUTDOWN"
        assert getattr(controller.orchestrator, "active_scope", None) is None


def test_t8_replanning_at_shutdown_becomes_failed():
    """T8: REPLANNING at shutdown becomes FAILED and does not resume."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        intent, plan = create_test_intent_and_plan(state=PlanState.REPLANNING)
        session = Session(session_id="interrupted_replanning", messages=[], workspace_path=str(tmp_path))
        session.state.active_plan = plan
        session.state.execution_intent = intent
        store.save(session)

        controller = HostController(workspace_path=tmp_path, session_store=store)
        res_state = controller.start_session(session_id="interrupted_replanning")

        assert res_state.active_plan.state == PlanState.FAILED
        assert res_state.active_plan.metadata.get("cancellation_reason") == "PROCESS_INTERRUPTED_AT_SHUTDOWN"
        assert getattr(controller.orchestrator, "active_scope", None) is None


def test_t9_blocked_preserves_blocked_semantics():
    """T9: BLOCKED preserves BLOCKED semantics and receives fresh scope."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        intent, plan = create_test_intent_and_plan(state=PlanState.BLOCKED)
        session = Session(session_id="blocked_1", messages=[], workspace_path=str(tmp_path))
        session.state.active_plan = plan
        session.state.execution_intent = intent
        store.save(session)

        controller = HostController(workspace_path=tmp_path, session_store=store)
        res_state = controller.start_session(session_id="blocked_1")

        assert res_state.active_plan.state == PlanState.BLOCKED
        scope = getattr(controller.orchestrator, "active_scope", None)
        assert scope is not None
        assert isinstance(scope, AuthorizedPlanScope)
        assert scope.plan_id == plan.plan_id
        assert scope.intent_id == intent.intent_id


def test_t10_draft_with_zero_steps_restores_without_authorization():
    """T10: DRAFT with zero steps restores but is not authorized/resumable."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        intent, plan = create_test_intent_and_plan(state=PlanState.DRAFT, steps=[])
        session = Session(session_id="draft_1", messages=[], workspace_path=str(tmp_path))
        session.state.active_plan = plan
        session.state.execution_intent = intent
        store.save(session)

        controller = HostController(workspace_path=tmp_path, session_store=store)
        res_state = controller.start_session(session_id="draft_1")

        assert res_state.active_plan.state == PlanState.DRAFT
        assert getattr(controller.orchestrator, "active_scope", None) is None


def test_t11_t12_validated_receives_fresh_scope_with_matching_identity():
    """
    T11: VALIDATED receives a fresh AuthorizedPlanScope.
    T12: Fresh scope has scope.intent_id == plan.intent_id, scope.plan_id == plan.plan_id, scope.plan_revision == plan.revision.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        intent, plan = create_test_intent_and_plan(intent_id="intent_42", plan_id="plan_42", revision=3, state=PlanState.VALIDATED)
        session = Session(session_id="validated_1", messages=[], workspace_path=str(tmp_path))
        session.state.active_plan = plan
        session.state.execution_intent = intent
        store.save(session)

        controller = HostController(workspace_path=tmp_path, session_store=store)
        res_state = controller.start_session(session_id="validated_1")

        assert res_state.active_plan.state == PlanState.VALIDATED
        scope = getattr(controller.orchestrator, "active_scope", None)
        assert scope is not None
        assert scope.intent_id == "intent_42"
        assert scope.plan_id == "plan_42"
        assert scope.plan_revision == 3


def test_t13_t14_waiting_for_approval_fresh_approval_handling():
    """
    T13: WAITING_FOR_APPROVAL does not reuse an old in-memory approval.
    T14: WAITING_FOR_APPROVAL does not execute before fresh approval.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        intent, plan = create_test_intent_and_plan(state=PlanState.WAITING_FOR_APPROVAL)
        session = Session(session_id="wfa_1", messages=[], workspace_path=str(tmp_path))
        session.state.active_plan = plan
        session.state.execution_intent = intent
        store.save(session)

        controller = HostController(workspace_path=tmp_path, session_store=store)
        res_state = controller.start_session(session_id="wfa_1")

        # Must remain in WAITING_FOR_APPROVAL
        assert res_state.active_plan.state == PlanState.WAITING_FOR_APPROVAL
        scope = getattr(controller.orchestrator, "active_scope", None)
        assert scope is not None
        assert scope.plan_id == plan.plan_id

        # A new pending approval request should be in PendingApprovalStore
        pending_store = controller.pending_approval_store
        assert pending_store is not None
        reqs = pending_store.get_pending_requests("wfa_1")
        assert len(reqs) == 1
        req = reqs[0]
        assert req.target_name == plan.plan_id


def test_waiting_for_approval_recovery_idempotency():
    """
    Verifies WAITING_FOR_APPROVAL recovery idempotency rules:
    1. First recovery WAITING -> 1 pending request.
    2. Second recovery of same session -> still exactly 1 pending request.
    3. Recovery of another session/plan -> creates its own request.
    4. Restart/fresh controller -> creates fresh request in new store without reusing old approval.
    5. No step execution occurs while in WAITING_FOR_APPROVAL.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        intent1, plan1 = create_test_intent_and_plan(intent_id="intent_w1", plan_id="plan_w1", state=PlanState.WAITING_FOR_APPROVAL)
        session1 = Session(session_id="wfa_sess_1", messages=[], workspace_path=str(tmp_path))
        session1.state.active_plan = plan1
        session1.state.execution_intent = intent1
        store.save(session1)

        intent2, plan2 = create_test_intent_and_plan(intent_id="intent_w2", plan_id="plan_w2", state=PlanState.WAITING_FOR_APPROVAL)
        session2 = Session(session_id="wfa_sess_2", messages=[], workspace_path=str(tmp_path))
        session2.state.active_plan = plan2
        session2.state.execution_intent = intent2
        store.save(session2)

        controller1 = HostController(workspace_path=tmp_path, session_store=store)

        # 1. First recovery of session 1 -> exactly 1 pending request
        res_state1 = controller1.start_session(session_id="wfa_sess_1")
        assert res_state1.active_plan.state == PlanState.WAITING_FOR_APPROVAL
        reqs_sess1_first = controller1.pending_approval_store.get_pending_requests("wfa_sess_1")
        assert len(reqs_sess1_first) == 1
        first_req_id = reqs_sess1_first[0].request_id

        # 2. Second recovery of session 1 (e.g. evicted from _active_sessions and loaded again) -> still exactly 1 pending request
        controller1._active_sessions.pop("wfa_sess_1", None)
        res_state1_again = controller1.get_session("wfa_sess_1")
        assert res_state1_again.active_plan.state == PlanState.WAITING_FOR_APPROVAL
        reqs_sess1_second = controller1.pending_approval_store.get_pending_requests("wfa_sess_1")
        assert len(reqs_sess1_second) == 1
        assert reqs_sess1_second[0].request_id == first_req_id

        # 3. Recovery of session 2 -> creates its own pending request
        res_state2 = controller1.start_session(session_id="wfa_sess_2")
        assert res_state2.active_plan.state == PlanState.WAITING_FOR_APPROVAL
        reqs_sess2 = controller1.pending_approval_store.get_pending_requests("wfa_sess_2")
        assert len(reqs_sess2) == 1
        assert reqs_sess2[0].request_id != first_req_id

        # 4. Restart (new controller / fresh process) -> creates fresh approval request without reusing old approval
        controller2 = HostController(workspace_path=tmp_path, session_store=store)
        res_state1_new_proc = controller2.start_session(session_id="wfa_sess_1")
        assert res_state1_new_proc.active_plan.state == PlanState.WAITING_FOR_APPROVAL
        reqs_proc2 = controller2.pending_approval_store.get_pending_requests("wfa_sess_1")
        assert len(reqs_proc2) == 1
        assert reqs_proc2[0].request_id != first_req_id  # Fresh request ID for new process run

        # 5. No step execution occurred throughout
        assert res_state1_new_proc.active_plan.state == PlanState.WAITING_FOR_APPROVAL


def test_t15_workspace_path_mismatch_prevents_resume():
    """T15: Workspace path mismatch prevents resume."""
    with tempfile.TemporaryDirectory() as tmpdir1, tempfile.TemporaryDirectory() as tmpdir2:
        path1 = Path(tmpdir1)
        path2 = Path(tmpdir2)

        db_path = path1 / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        intent, plan = create_test_intent_and_plan(state=PlanState.VALIDATED)
        session = Session(session_id="ws_mismatch", messages=[], workspace_path=str(path1))
        session.state.workspace_path = str(path1)
        session.state.metadata["workspace_path"] = str(path1)
        session.state.active_plan = plan
        session.state.execution_intent = intent
        store.save(session)

        # HostController initialized with path2 (mismatched workspace)
        controller = HostController(workspace_path=path2, session_store=store)
        res_state = controller.start_session(session_id="ws_mismatch")

        assert res_state.active_plan.state == PlanState.FAILED
        assert res_state.active_plan.metadata.get("cancellation_reason") == "WORKSPACE_UNAVAILABLE"
        assert getattr(controller.orchestrator, "active_scope", None) is None


def test_t16_workspace_missing_or_not_directory_prevents_resume():
    """T16: Workspace missing/not-directory prevents resume."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "sessions.sqlite3"
        store = SQLiteSessionStore(db_path)

        fake_nonexistent_ws = str(tmp_path / "does_not_exist_xyz123")
        intent, plan = create_test_intent_and_plan(state=PlanState.VALIDATED)
        session = Session(session_id="ws_missing", messages=[], workspace_path=fake_nonexistent_ws)
        session.state.active_plan = plan
        session.state.execution_intent = intent
        store.save(session)

        controller = HostController(workspace_path=tmp_path, session_store=store)
        # Manually force controller.workspace to fake_nonexistent_ws for testing missing dir
        controller.workspace = Path(fake_nonexistent_ws)
        res_state = controller.start_session(session_id="ws_missing")

        assert res_state.active_plan.state == PlanState.FAILED
        assert res_state.active_plan.metadata.get("cancellation_reason") == "WORKSPACE_UNAVAILABLE"
        assert getattr(controller.orchestrator, "active_scope", None) is None
