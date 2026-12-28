"""
Mandatory Test Suite for ADA 0.5-A.2.2 Runtime Scope Enforcement.
Tests all 17 mandatory security, governance, and scope enforcement invariants.
"""

from pathlib import Path
import pytest

from ada.domain.intent import ExecutionIntent, IntentMode
from ada.domain.plan import AuthorizedPlanScope, StructuredPlan, PlanStep
from ada.planning.validator import PlanValidator, PlanValidationError
from ada.security.modes import Capability, ModeRegistry
from ada.security.permissions import Policy
from ada.security.policy_engine import (
    PolicyDecision,
    PolicyEngine,
    PolicyEvaluationContext,
    PolicyVerdict,
)
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.bootstrap import build_canonical_tool_registry
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.registry import ToolRegistry


@pytest.fixture
def workspace_path(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "src").mkdir(parents=True, exist_ok=True)
    (ws / "src" / "main.py").write_text("print('hello')")
    (ws / "src_hacked").mkdir(parents=True, exist_ok=True)
    (ws / "src_hacked" / "secret.py").write_text("secret = 123")
    return ws


def test_1_intent_id_unique_per_instance():
    """Test 1: intent_id unique per ExecutionIntent instance."""
    intent1 = ExecutionIntent.direct_execution()
    intent2 = ExecutionIntent.direct_execution()
    assert intent1.intent_id
    assert intent2.intent_id
    assert intent1.intent_id != intent2.intent_id


def test_2_authorized_scope_contains_correct_intent_id():
    """Test 2: Authorized scope contains correct intent_id."""
    intent = ExecutionIntent.direct_execution(target_paths=("src/main.py",))
    plan = StructuredPlan.create(
        goal="Test goal",
        intent_id=intent.intent_id,
        steps=[PlanStep(id="s1", objective="Obj", allowed_tools=["read_files"], affected_paths=["src/main.py"], verification_criteria=["OK"])],
    )
    validator = PlanValidator()
    scope = validator.authorize(plan, intent=intent)
    assert scope.intent_id == intent.intent_id


def test_3_authorized_scope_contains_correct_plan_revision():
    """Test 3: Authorized scope contains correct plan_revision."""
    intent = ExecutionIntent.direct_execution()
    plan = StructuredPlan.create(
        goal="Test revision",
        intent_id=intent.intent_id,
        steps=[PlanStep(id="s1", objective="Obj", allowed_tools=["read_files"], affected_paths=["src/main.py"], verification_criteria=["OK"])],
    )
    plan.revision = 2
    validator = PlanValidator()
    scope = validator.authorize(plan, intent=intent)
    assert scope.plan_revision == 2


def test_4_scope_from_revision_n_rejected_for_revision_n_plus_1(workspace_path: Path):
    """Test 4: Scope from revision N rejected for revision N+1."""
    engine = PolicyEngine()
    scope_n = AuthorizedPlanScope(
        plan_id="plan_001",
        intent_id="intent_001",
        plan_revision=1,
        authorized_tools=frozenset(["read_files"]),
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
    )
    ctx = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="read_files",
        is_planned_step=True,
        intent_id="intent_001",
        plan_id="plan_001",
        plan_revision=2,  # Revision mismatch (2 != 1)
        authorized_scope=scope_n,
        target_paths=("src/main.py",),
    )
    decision = engine.evaluate(ctx)
    assert decision.verdict == PolicyVerdict.DENY
    assert "plan_revision" in decision.reason


def test_5_authorized_tool_allowed(workspace_path: Path):
    """Test 5: Authorized tool allowed by PolicyEngine."""
    engine = PolicyEngine()
    scope = AuthorizedPlanScope(
        plan_id="plan_001",
        intent_id="intent_001",
        plan_revision=0,
        authorized_tools=frozenset(["read_files"]),
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
    )
    ctx = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="read_files",
        is_planned_step=True,
        intent_id="intent_001",
        plan_id="plan_001",
        plan_revision=0,
        authorized_scope=scope,
        target_paths=("src/main.py",),
    )
    decision = engine.evaluate(ctx)
    assert decision.verdict == PolicyVerdict.ALLOW


def test_6_unauthorized_tool_denied(workspace_path: Path):
    """Test 6: Unauthorized tool denied by PolicyEngine."""
    engine = PolicyEngine()
    scope = AuthorizedPlanScope(
        plan_id="plan_001",
        intent_id="intent_001",
        plan_revision=0,
        authorized_tools=frozenset(["read_files"]),  # shell excluded
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
    )
    ctx = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="shell",
        is_planned_step=True,
        intent_id="intent_001",
        plan_id="plan_001",
        plan_revision=0,
        authorized_scope=scope,
        target_paths=(),
    )
    decision = engine.evaluate(ctx)
    assert decision.verdict == PolicyVerdict.DENY
    assert "not in AuthorizedPlanScope allowed tools" in decision.reason


def test_7_authorized_path_allowed(workspace_path: Path):
    """Test 7: Authorized path allowed by PolicyEngine."""
    engine = PolicyEngine()
    scope = AuthorizedPlanScope(
        plan_id="plan_001",
        intent_id="intent_001",
        plan_revision=0,
        authorized_tools=frozenset(["read_files"]),
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
    )
    ctx = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="read_files",
        is_planned_step=True,
        intent_id="intent_001",
        plan_id="plan_001",
        plan_revision=0,
        authorized_scope=scope,
        target_paths=("src/main.py",),
    )
    decision = engine.evaluate(ctx)
    assert decision.verdict == PolicyVerdict.ALLOW


def test_8_unauthorized_path_denied(workspace_path: Path):
    """Test 8: Unauthorized path denied by PolicyEngine."""
    engine = PolicyEngine()
    scope = AuthorizedPlanScope(
        plan_id="plan_001",
        intent_id="intent_001",
        plan_revision=0,
        authorized_tools=frozenset(["read_files"]),
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
    )
    ctx = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="read_files",
        is_planned_step=True,
        intent_id="intent_001",
        plan_id="plan_001",
        plan_revision=0,
        authorized_scope=scope,
        target_paths=("secret.txt",),  # Unauthorized path
    )
    decision = engine.evaluate(ctx)
    assert decision.verdict == PolicyVerdict.DENY
    assert "outside AuthorizedPlanScope allowed paths" in decision.reason


def test_9_path_sibling_prefix_attack_denied(workspace_path: Path):
    """Test 9: Path sibling-prefix attack denied (src_hacked vs src)."""
    engine = PolicyEngine()
    scope = AuthorizedPlanScope(
        plan_id="plan_001",
        intent_id="intent_001",
        plan_revision=0,
        authorized_tools=frozenset(["read_files"]),
        authorized_paths=frozenset(["src"]),  # Only src/ authorized
        max_steps_authorized=10,
    )
    ctx = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="read_files",
        is_planned_step=True,
        intent_id="intent_001",
        plan_id="plan_001",
        plan_revision=0,
        authorized_scope=scope,
        target_paths=("src_hacked/secret.py",),  # Sibling prefix attack
    )
    decision = engine.evaluate(ctx)
    assert decision.verdict == PolicyVerdict.DENY
    assert "outside AuthorizedPlanScope allowed paths" in decision.reason


def test_10_traversal_denied(workspace_path: Path):
    """Test 10: Path traversal ('..') denied."""
    engine = PolicyEngine()
    scope = AuthorizedPlanScope(
        plan_id="plan_001",
        intent_id="intent_001",
        plan_revision=0,
        authorized_tools=frozenset(["read_files"]),
        authorized_paths=frozenset(["src"]),
        max_steps_authorized=10,
    )
    ctx = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="read_files",
        is_planned_step=True,
        intent_id="intent_001",
        plan_id="plan_001",
        plan_revision=0,
        authorized_scope=scope,
        target_paths=("src/../src_hacked/secret.py",),
    )
    decision = engine.evaluate(ctx)
    assert decision.verdict == PolicyVerdict.DENY


def test_11_planned_action_without_scope_denied(workspace_path: Path):
    """Test 11: Planned action without scope denied (is_planned_step=True, scope=None -> DENY)."""
    engine = PolicyEngine()
    ctx = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="read_files",
        is_planned_step=True,
        authorized_scope=None,
    )
    decision = engine.evaluate(ctx)
    assert decision.verdict == PolicyVerdict.DENY
    assert "no AuthorizedPlanScope was provided" in decision.reason


def test_12_non_planned_action_without_scope_preserves_existing_behavior(workspace_path: Path):
    """Test 12: Non-planned action without scope preserves existing mode capability behavior."""
    engine = PolicyEngine()
    ctx = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="read_files",
        is_planned_step=False,
        authorized_scope=None,
    )
    decision = engine.evaluate(ctx)
    assert decision.verdict == PolicyVerdict.ALLOW


def test_13_out_of_scope_action_returns_deny_never_ask_approval(workspace_path: Path):
    """Test 13: Out-of-scope action returns DENY, never ASK_APPROVAL."""
    engine = PolicyEngine()
    scope = AuthorizedPlanScope(
        plan_id="plan_001",
        intent_id="intent_001",
        plan_revision=0,
        authorized_tools=frozenset(["read_files"]),  # apply_patch NOT in scope
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
    )
    # Mode CODE has WRITE_WORKSPACE in approval_required_capabilities
    ctx = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="apply_patch",
        is_planned_step=True,
        intent_id="intent_001",
        plan_id="plan_001",
        plan_revision=0,
        authorized_scope=scope,
        target_paths=("src/main.py",),
    )
    decision = engine.evaluate(ctx)
    assert decision.verdict == PolicyVerdict.DENY  # MUST be DENY, not ASK_APPROVAL


def test_14_in_scope_action_requiring_approval_returns_ask_approval(workspace_path: Path):
    """Test 14: In-scope action requiring approval returns ASK_APPROVAL."""
    engine = PolicyEngine()
    scope = AuthorizedPlanScope(
        plan_id="plan_001",
        intent_id="intent_001",
        plan_revision=0,
        authorized_tools=frozenset(["apply_patch"]),  # apply_patch IS in scope
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
    )
    ctx = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="apply_patch",
        is_planned_step=True,
        intent_id="intent_001",
        plan_id="plan_001",
        plan_revision=0,
        authorized_scope=scope,
        target_paths=("src/main.py",),
    )
    decision = engine.evaluate(ctx)
    assert decision.verdict == PolicyVerdict.ASK_APPROVAL


def test_15_approval_preserves_authorized_scope(workspace_path: Path):
    """Test 15: Human approval preserves authorized scope (cannot expand scope)."""
    policy = Policy(workspace_root=workspace_path)
    registry = build_canonical_tool_registry(workspace=workspace_path, policy=policy)
    approvals = ApprovalManager()
    audit = AuditLog(path=workspace_path / "audit.json")
    engine = PolicyEngine()

    dispatcher = ToolDispatcher(
        registry=registry,
        policy=policy,
        approvals=approvals,
        audit=audit,
        policy_engine=engine,
        active_mode="CODE",
    )

    scope = AuthorizedPlanScope(
        plan_id="plan_001",
        intent_id="intent_001",
        plan_revision=0,
        authorized_tools=frozenset(["read_files"]),  # apply_patch NOT in scope
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
    )

    # Dispatching apply_patch (out of scope) should raise PermissionError (DENY) immediately without calling approvals
    with pytest.raises(PermissionError) as exc_info:
        dispatcher.dispatch("apply_patch", {"path": "src/main.py", "content": "print('hello2')"}, authorized_scope=scope, is_planned_step=True, intent_id="intent_001")
    assert "not in AuthorizedPlanScope" in str(exc_info.value)


def test_16_no_dispatcher_mutable_active_scope(workspace_path: Path):
    """Test 16: No dispatcher mutable active scope (scope is passed per-call)."""
    policy = Policy(workspace_root=workspace_path)
    registry = build_canonical_tool_registry(workspace=workspace_path, policy=policy)
    approvals = ApprovalManager()
    audit = AuditLog(path=workspace_path / "audit.json")
    engine = PolicyEngine()

    dispatcher = ToolDispatcher(
        registry=registry,
        policy=policy,
        approvals=approvals,
        audit=audit,
        policy_engine=engine,
        active_mode="CODE",
    )

    assert not hasattr(dispatcher, "active_plan_scope")


def test_17_multiple_scopes_evaluated_independently_per_call(workspace_path: Path):
    """Test 17: Multiple scopes evaluated independently per call without state leakage."""
    policy = Policy(workspace_root=workspace_path)
    registry = build_canonical_tool_registry(workspace=workspace_path, policy=policy)
    approvals = ApprovalManager()
    audit = AuditLog(path=workspace_path / "audit.json")
    engine = PolicyEngine()

    from ada.sessions.models import Session
    from ada.sessions.sqlite import SQLiteSessionStore

    store = SQLiteSessionStore(workspace_path / ".ada" / "test_17_sessions.sqlite3")
    store.save(Session(session_id="sess_17", messages=[], workspace_path=str(workspace_path)))

    dispatcher = ToolDispatcher(
        registry=registry,
        policy=policy,
        approvals=approvals,
        audit=audit,
        policy_engine=engine,
        active_mode="CODE",
        active_session_id="sess_17",
        session_store=store,
    )

    scope_a = AuthorizedPlanScope(
        plan_id="plan_A",
        intent_id="intent_A",
        plan_revision=0,
        authorized_tools=frozenset(["read_files"]),
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
    )

    scope_b = AuthorizedPlanScope(
        plan_id="plan_B",
        intent_id="intent_B",
        plan_revision=0,
        authorized_tools=frozenset(["list_files"]),
        authorized_paths=frozenset(["src"]),
        max_steps_authorized=10,
    )

    # Call with scope_a: read_files allowed, list_files denied
    obs_a1 = dispatcher.dispatch("read_files", {"paths": ["src/main.py"]}, authorized_scope=scope_a, is_planned_step=True, intent_id="intent_A", plan_id="plan_A", plan_revision=0, step_id="step_a1", return_observation=True)
    assert obs_a1.success is True

    obs_a2 = dispatcher.dispatch("list_files", {"path": "src"}, authorized_scope=scope_a, is_planned_step=True, intent_id="intent_A", plan_id="plan_A", plan_revision=0, step_id="step_a2", return_observation=True)
    assert obs_a2.success is False

    # Call with scope_b: list_files allowed, read_files denied
    obs_b1 = dispatcher.dispatch("list_files", {"path": "src"}, authorized_scope=scope_b, is_planned_step=True, intent_id="intent_B", plan_id="plan_B", plan_revision=0, step_id="step_b1", return_observation=True)
    assert obs_b1.success is True

    obs_b2 = dispatcher.dispatch("read_files", {"paths": ["src/main.py"]}, authorized_scope=scope_b, is_planned_step=True, intent_id="intent_B", plan_id="plan_B", plan_revision=0, step_id="step_b2", return_observation=True)
    assert obs_b2.success is False


def test_18_intent_id_independent_source_and_missing_intent_id_denied(workspace_path: Path):
    """Test 18: Independent caller intent_id requirement and missing intent_id fail-closed (R4 Blocker 1)."""
    engine = PolicyEngine()
    scope = AuthorizedPlanScope(
        plan_id="plan_001",
        intent_id="intent_VALID",
        plan_revision=0,
        authorized_tools=frozenset(["read_files"]),
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
    )

    # 1. Matching caller intent_id -> ALLOW
    ctx_valid = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="read_files",
        is_planned_step=True,
        intent_id="intent_VALID",
        plan_id="plan_001",
        plan_revision=0,
        authorized_scope=scope,
        target_paths=("src/main.py",),
    )
    assert engine.evaluate(ctx_valid).verdict == PolicyVerdict.ALLOW

    # 2. Mismatched caller intent_id -> DENY
    ctx_mismatch = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="read_files",
        is_planned_step=True,
        intent_id="intent_HACKED",
        plan_id="plan_001",
        plan_revision=0,
        authorized_scope=scope,
        target_paths=("src/main.py",),
    )
    res_mismatch = engine.evaluate(ctx_mismatch)
    assert res_mismatch.verdict == PolicyVerdict.DENY
    assert "intent_id" in res_mismatch.reason

    # 3. Missing caller intent_id + scope present -> DENY
    ctx_missing = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="read_files",
        is_planned_step=True,
        intent_id="",  # Empty
        plan_id="plan_001",
        plan_revision=0,
        authorized_scope=scope,
        target_paths=("src/main.py",),
    )
    res_missing = engine.evaluate(ctx_missing)
    assert res_missing.verdict == PolicyVerdict.DENY
    assert "missing independent caller intent_id" in res_missing.reason


def test_19_plan_validator_path_containment_semantics(workspace_path: Path):
    """Test 19: PlanValidator uses canonical path containment semantics (R4 Blocker 2)."""
    validator = PlanValidator(workspace=workspace_path)
    intent = ExecutionIntent.mutation_gated(target_paths=("src",))

    # 1. Subpath src/main.py inside target_paths ("src") -> ACCEPTED
    plan_valid = StructuredPlan.create(
        goal="Test subpath",
        intent_id=intent.intent_id,
        steps=[PlanStep(id="s1", objective="Obj", allowed_tools=["read_files"], affected_paths=["src/main.py"], verification_criteria=["OK"])],
    )
    scope = validator.authorize(plan_valid, intent=intent)
    assert scope is not None
    assert "src/main.py" in scope.authorized_paths

    # 2. Outside path tests/test_x.py -> DENIED
    plan_invalid = StructuredPlan.create(
        goal="Test outside path",
        intent_id=intent.intent_id,
        steps=[PlanStep(id="s1", objective="Obj", allowed_tools=["read_files"], affected_paths=["tests/test_x.py"], verification_criteria=["OK"])],
    )
    with pytest.raises(PlanValidationError) as exc_info:
        validator.authorize(plan_invalid, intent=intent)
    assert "outside ExecutionIntent target_paths" in str(exc_info.value)


def test_20_declarative_target_path_params_per_tool():
    """Test 20: Declarative target_path_params per tool definition (R4 Blocker 3)."""
    from ada.tools.definitions import get_canonical_tool_definition

    read_def = get_canonical_tool_definition("read_files")
    assert read_def.target_path_params == ("paths",)
    assert read_def.extract_target_paths({"paths": ["src/main.py"]}) == ("src/main.py",)

    web_def = get_canonical_tool_definition("fetch_web")
    assert web_def.target_path_params == ()
    # Non-filesystem tool with "path" argument should NOT extract it as filesystem path
    assert web_def.extract_target_paths({"path": "/api/v1", "url": "https://example.com"}) == ()

    git_def = get_canonical_tool_definition("git")
    assert git_def.target_path_params == ("path", "repo_path")
    assert git_def.extract_target_paths({"path": "src", "operation": "status"}) == ("src",)


def test_21_is_planned_step_explicit_signal_and_inconsistent_state_denied(workspace_path: Path):
    """Test 21: is_planned_step is an explicit caller signal and inconsistent state is DENIED (R4 Blocker 4)."""
    engine = PolicyEngine()
    scope = AuthorizedPlanScope(
        plan_id="plan_001",
        intent_id="intent_001",
        plan_revision=0,
        authorized_tools=frozenset(["read_files"]),
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
    )

    # non-planned step + authorized_scope present -> Inconsistent state -> DENY
    ctx_inconsistent = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="read_files",
        is_planned_step=False,  # Signal says non-planned
        intent_id="intent_001",
        plan_id="plan_001",
        plan_revision=0,
        authorized_scope=scope,  # But scope is attached
        target_paths=("src/main.py",),
    )
    decision = engine.evaluate(ctx_inconsistent)
    assert decision.verdict == PolicyVerdict.DENY
    assert "Inconsistent state" in decision.reason


def test_22_positive_e2e_approval_flow_preserves_identity(workspace_path: Path):
    """Test 22: Positive E2E approval flow for in-scope action preserves identity (R4 Blocker 5)."""
    policy = Policy(workspace_root=workspace_path)
    registry = build_canonical_tool_registry(workspace=workspace_path, policy=policy)

    # Custom approval manager that auto-approves
    approvals = ApprovalManager()
    class AutoApproveManager(ApprovalManager):
        def request(self, tool_name: str, arguments: dict, session_id: str = "") -> bool:
            return True

    auto_approvals = AutoApproveManager()
    audit = AuditLog(path=workspace_path / "audit.json")
    engine = PolicyEngine()

    from ada.sessions.models import Session
    from ada.sessions.sqlite import SQLiteSessionStore

    store = SQLiteSessionStore(workspace_path / ".ada" / "test_22_sessions.sqlite3")
    store.save(Session(session_id="sess_22", messages=[], workspace_path=str(workspace_path)))

    dispatcher = ToolDispatcher(
        registry=registry,
        policy=policy,
        approvals=auto_approvals,
        audit=audit,
        policy_engine=engine,
        active_mode="CODE",
        active_session_id="sess_22",
        session_store=store,
    )

    scope = AuthorizedPlanScope(
        plan_id="plan_001",
        intent_id="intent_001",
        plan_revision=1,
        authorized_tools=frozenset(["apply_patch"]),  # apply_patch IS in scope
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
    )

    # In CODE mode, apply_patch is in-scope but requires approval (WRITE_WORKSPACE capability)
    # Dispatching with auto_approvals should pass PolicyEngine ASK_APPROVAL, get approved, and execute apply_patch
    obs = dispatcher.dispatch(
        "apply_patch",
        {"path": "src/main.py", "content": "print('hello_approved')"},
        authorized_scope=scope,
        is_planned_step=True,
        intent_id="intent_001",
        plan_id="plan_001",
        plan_revision=1,
        step_id="step_1",
        return_observation=True,
    )
    assert obs.success is True
    assert (workspace_path / "src" / "main.py").read_text() == "print('hello_approved')"


def test_23_empty_scope_fail_closed_semantics(workspace_path: Path):
    """Test 23: Mandatory Empty Scope Fail-Closed Semantics (R5 Blocker)."""
    engine = PolicyEngine()

    # Test 1: planned + empty authorized_tools -> DENY
    scope_empty_tools = AuthorizedPlanScope(
        plan_id="p1", intent_id="i1", plan_revision=0,
        authorized_tools=frozenset(),  # empty tools
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
    )
    ctx_1 = PolicyEvaluationContext(
        session_id="s1", active_mode="CODE", workspace_root=workspace_path,
        action_name="read_files", is_planned_step=True, intent_id="i1", plan_id="p1", plan_revision=0,
        authorized_scope=scope_empty_tools, target_paths=("src/main.py",),
    )
    res_1 = engine.evaluate(ctx_1)
    assert res_1.verdict == PolicyVerdict.DENY
    assert "not in AuthorizedPlanScope allowed tools" in res_1.reason

    # Test 2: planned + scope.authorized_tools = {"read_files"} + action = read_files -> no DENY by scope
    scope_read_tool = AuthorizedPlanScope(
        plan_id="p1", intent_id="i1", plan_revision=0,
        authorized_tools=frozenset(["read_files"]),
        authorized_paths=frozenset(["src/main.py"]),
        max_steps_authorized=10,
    )
    ctx_2 = PolicyEvaluationContext(
        session_id="s1", active_mode="CODE", workspace_root=workspace_path,
        action_name="read_files", is_planned_step=True, intent_id="i1", plan_id="p1", plan_revision=0,
        authorized_scope=scope_read_tool, target_paths=("src/main.py",),
    )
    assert engine.evaluate(ctx_2).verdict == PolicyVerdict.ALLOW

    # Test 3: planned + scope.authorized_tools = {"read_files"} + action = apply_patch -> DENY
    ctx_3 = PolicyEvaluationContext(
        session_id="s1", active_mode="CODE", workspace_root=workspace_path,
        action_name="apply_patch", is_planned_step=True, intent_id="i1", plan_id="p1", plan_revision=0,
        authorized_scope=scope_read_tool, target_paths=("src/main.py",),
    )
    res_3 = engine.evaluate(ctx_3)
    assert res_3.verdict == PolicyVerdict.DENY
    assert "not in AuthorizedPlanScope allowed tools" in res_3.reason

    # Test 4: planned + scope.authorized_paths = {} + target_paths = ("src/main.py",) -> DENY
    scope_empty_paths = AuthorizedPlanScope(
        plan_id="p1", intent_id="i1", plan_revision=0,
        authorized_tools=frozenset(["read_files"]),
        authorized_paths=frozenset(),  # empty paths
        max_steps_authorized=10,
    )
    ctx_4 = PolicyEvaluationContext(
        session_id="s1", active_mode="CODE", workspace_root=workspace_path,
        action_name="read_files", is_planned_step=True, intent_id="i1", plan_id="p1", plan_revision=0,
        authorized_scope=scope_empty_paths, target_paths=("src/main.py",),
    )
    res_4 = engine.evaluate(ctx_4)
    assert res_4.verdict == PolicyVerdict.DENY
    assert "outside AuthorizedPlanScope allowed paths" in res_4.reason

    # Test 5: planned + scope.authorized_paths = {"src"} + target_paths = ("src/main.py",) -> ALLOW
    scope_src_path = AuthorizedPlanScope(
        plan_id="p1", intent_id="i1", plan_revision=0,
        authorized_tools=frozenset(["read_files"]),
        authorized_paths=frozenset(["src"]),
        max_steps_authorized=10,
    )
    ctx_5 = PolicyEvaluationContext(
        session_id="s1", active_mode="CODE", workspace_root=workspace_path,
        action_name="read_files", is_planned_step=True, intent_id="i1", plan_id="p1", plan_revision=0,
        authorized_scope=scope_src_path, target_paths=("src/main.py",),
    )
    assert engine.evaluate(ctx_5).verdict == PolicyVerdict.ALLOW

    # Test 6: planned + scope.authorized_paths = {"src"} + target_paths = ("tests/test.py",) -> DENY
    ctx_6 = PolicyEvaluationContext(
        session_id="s1", active_mode="CODE", workspace_root=workspace_path,
        action_name="read_files", is_planned_step=True, intent_id="i1", plan_id="p1", plan_revision=0,
        authorized_scope=scope_src_path, target_paths=("tests/test.py",),
    )
    res_6 = engine.evaluate(ctx_6)
    assert res_6.verdict == PolicyVerdict.DENY
    assert "outside AuthorizedPlanScope allowed paths" in res_6.reason

    # Test 7: planned + scope = None -> DENY
    ctx_7 = PolicyEvaluationContext(
        session_id="s1", active_mode="CODE", workspace_root=workspace_path,
        action_name="read_files", is_planned_step=True, intent_id="i1", plan_id="p1", plan_revision=0,
        authorized_scope=None, target_paths=("src/main.py",),
    )
    res_7 = engine.evaluate(ctx_7)
    assert res_7.verdict == PolicyVerdict.DENY
    assert "no AuthorizedPlanScope was provided" in res_7.reason

    # Test 8: non-planned + scope = None -> ALLOW (existing mode behavior)
    ctx_8 = PolicyEvaluationContext(
        session_id="s1", active_mode="CODE", workspace_root=workspace_path,
        action_name="read_files", is_planned_step=False, intent_id="", plan_id="", plan_revision=0,
        authorized_scope=None, target_paths=("src/main.py",),
    )
    assert engine.evaluate(ctx_8).verdict == PolicyVerdict.ALLOW


def test_24_a23_new_revision_receives_new_scope(workspace_path: Path):
    """Test 24 (A.2.3-A): Replan produces new revision and PlanValidator authorizes new scope for revision N+1."""
    intent = ExecutionIntent.direct_execution(target_paths=("src/main.py", "src/helper.py"))
    validator = PlanValidator(workspace=workspace_path)
    plan_rev0 = StructuredPlan.create(
        goal="Goal",
        intent_id=intent.intent_id,
        steps=[PlanStep(id="s1", objective="Obj1", allowed_tools=["read_files"], affected_paths=["src/main.py"], verification_criteria=["Verified"])],
    )
    scope_rev0 = validator.authorize(plan_rev0, intent=intent)
    assert scope_rev0.plan_revision == 0
    assert scope_rev0.plan_id == plan_rev0.plan_id
    assert scope_rev0.intent_id == intent.intent_id

    # Simulate replan creating plan_rev1 (revision=1)
    plan_rev1 = StructuredPlan(
        plan_id=plan_rev0.plan_id,
        intent_id=intent.intent_id,
        goal=plan_rev0.goal,
        steps=[PlanStep(id="s1_rev", objective="Obj1 rev", allowed_tools=["read_files", "search"], affected_paths=["src/helper.py"], verification_criteria=["Verified"])],
        revision=1,
    )
    scope_rev1 = validator.authorize(plan_rev1, intent=intent)
    assert scope_rev1.plan_revision == 1
    assert scope_rev1.plan_id == plan_rev0.plan_id
    assert scope_rev1.intent_id == intent.intent_id
    assert "search" in scope_rev1.authorized_tools
    assert "src/helper.py" in scope_rev1.authorized_paths


def test_25_a23_old_scope_cannot_authorize_new_revision(workspace_path: Path):
    """Test 25 (A.2.3-A): PolicyEngine DENIES execution when context has plan_revision N+1 but scope is revision N."""
    engine = PolicyEngine()
    intent = ExecutionIntent.direct_execution(target_paths=("src/main.py",))
    validator = PlanValidator(workspace=workspace_path)
    plan_rev0 = StructuredPlan.create(
        goal="Goal",
        intent_id=intent.intent_id,
        steps=[PlanStep(id="s1", objective="Obj", allowed_tools=["read_files"], affected_paths=["src/main.py"], verification_criteria=["Verified"])],
    )
    scope_rev0 = validator.authorize(plan_rev0, intent=intent)

    # Dispatch attempt for revision 1 using scope_rev0 (revision 0) -> DENY
    ctx = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="read_files",
        is_planned_step=True,
        intent_id=intent.intent_id,
        plan_id=plan_rev0.plan_id,
        plan_revision=1,  # New revision!
        authorized_scope=scope_rev0,  # Old scope (revision 0)
        target_paths=("src/main.py",),
    )
    decision = engine.evaluate(ctx)
    assert decision.verdict == PolicyVerdict.DENY
    assert "plan_revision" in decision.reason


def test_26_a23_new_scope_can_authorize_new_revision(workspace_path: Path):
    """Test 26 (A.2.3-A): PolicyEngine ALLOWS execution when new scope matching revision N+1 is provided."""
    engine = PolicyEngine()
    intent = ExecutionIntent.direct_execution(target_paths=("src/main.py",))
    validator = PlanValidator(workspace=workspace_path)
    plan_rev1 = StructuredPlan(
        plan_id="p100",
        intent_id=intent.intent_id,
        goal="Goal",
        steps=[PlanStep(id="s1", objective="Obj", allowed_tools=["read_files"], affected_paths=["src/main.py"], verification_criteria=["Verified"])],
        revision=1,
    )
    scope_rev1 = validator.authorize(plan_rev1, intent=intent)

    ctx = PolicyEvaluationContext(
        session_id="s1",
        active_mode="CODE",
        workspace_root=workspace_path,
        action_name="read_files",
        is_planned_step=True,
        intent_id=intent.intent_id,
        plan_id="p100",
        plan_revision=1,  # Matches scope_rev1!
        authorized_scope=scope_rev1,
        target_paths=("src/main.py",),
    )
    decision = engine.evaluate(ctx)
    assert decision.verdict == PolicyVerdict.ALLOW


def test_27_a23_intent_ceiling_remains_enforced(workspace_path: Path):
    """Test 27 (A.2.3-A): Replan attempting to exceed ExecutionIntent target_paths or tools is rejected by PlanValidator."""
    intent = ExecutionIntent.direct_execution(target_paths=("src/allowed.py",))
    validator = PlanValidator(workspace=workspace_path)

    plan_violating = StructuredPlan(
        plan_id="p101",
        intent_id=intent.intent_id,
        goal="Violating replan",
        steps=[PlanStep(id="s1", objective="Obj", allowed_tools=["read_files"], affected_paths=["etc/shadow"], verification_criteria=["Verified"])],
        revision=1,
    )
    with pytest.raises(PlanValidationError) as exc_info:
        validator.authorize(plan_violating, intent=intent)
    assert "outside ExecutionIntent target_paths" in str(exc_info.value)


def test_28_a23_failed_authorization_retains_no_valid_scope(workspace_path: Path):
    """Test 28 (A.2.3-A): If PlanValidator authorization fails for revised plan, no scope is produced for the new revision."""
    intent = ExecutionIntent.analysis_only(target_paths=("src/main.py",))  # read_only=True
    validator = PlanValidator(workspace=workspace_path)

    plan_mutating_replan = StructuredPlan(
        plan_id="p102",
        intent_id=intent.intent_id,
        goal="Mutating replan in read-only intent",
        steps=[PlanStep(id="s1", objective="Obj", allowed_tools=["apply_patch"], affected_paths=["src/main.py"], verification_criteria=["Verified"])],
        revision=1,
    )
    with pytest.raises(PlanValidationError):
        validator.authorize(plan_mutating_replan, intent=intent)
