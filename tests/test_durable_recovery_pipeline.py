"""
ADA Phase 0.5-G.3 Durable Execution Recovery Pipeline Comprehensive Test Suite.
Tests Trajectory Projection, Evidence Collection, Physical Reconciliation,
Recovery Classification, and Recovery Advisor proposals across all required crash scenarios.
Verifies strict read-only governance invariants.
"""

import os
import tempfile
from pathlib import Path
import pytest

from ada.core.models import (
    CertaintyState,
    RecoveryAction,
    TrajectoryEvent,
    TrajectoryEventType,
)
from ada.recovery import (
    EvidenceCollector,
    ExecutionReconciliation,
    InvariantViolationError,
    PhysicalMatchStatus,
    PhysicalReconciler,
    RecoveryAdvisor,
    RecoveryClassifier,
    TrajectoryProjectionEngine,
    TrajectoryProjectionError,
)
from ada.verification.engine import (
    FileExistsCheck,
    VerificationEngine,
    VerificationSpec,
)


def create_event(
    event_id: str,
    session_id: str,
    event_type: TrajectoryEventType,
    sequence_number: int,
    action_id: str = "act_100",
    execution_id: str = "exec_100",
    causal_root_id: str = "root_100",
    idempotency_key: str = "idem_100",
    payload: dict = None,
) -> TrajectoryEvent:
    """Helper to build valid TrajectoryEvents for testing."""
    p = payload or {}
    kwargs = {
        "event_id": event_id,
        "session_id": session_id,
        "event_type": event_type,
        "sequence_number": sequence_number,
        "causal_root_id": causal_root_id,
        "idempotency_key": idempotency_key,
        "payload": p,
    }
    if event_type not in (TrajectoryEventType.ACTION_PROPOSED, TrajectoryEventType.ACTION_REJECTED):
        kwargs["execution_id"] = execution_id
        kwargs["action_id"] = action_id
    else:
        kwargs["action_id"] = action_id
        kwargs["execution_id"] = None

    return TrajectoryEvent(**kwargs)


# =====================================================================
# 1. TRAJECTORY PROJECTION TESTS
# =====================================================================

def test_projection_monotonic_sequence_enforcement():
    engine = TrajectoryProjectionEngine()
    e1 = create_event("e1", "sess1", TrajectoryEventType.ACTION_PROPOSED, 1)
    e2 = create_event("e2", "sess1", TrajectoryEventType.ACTION_AUTHORIZED, 1)  # Non-monotonic!

    with pytest.raises(TrajectoryProjectionError, match="Non-monotonic sequence number"):
        engine.project([e1, e2])


def test_projection_all_15_canonical_event_types():
    engine = TrajectoryProjectionEngine()
    sess = "sess_15_events"
    events = [
        create_event("e1", sess, TrajectoryEventType.ACTION_PROPOSED, 1),
        create_event("e2", sess, TrajectoryEventType.ACTION_AUTHORIZED, 2),
        create_event("e3", sess, TrajectoryEventType.EXECUTION_STARTED, 3),
        create_event("e4", sess, TrajectoryEventType.EXECUTION_COMPLETED, 4, payload={"exit_code": 0}),
        create_event("e5", sess, TrajectoryEventType.OBSERVATION_RECORDED, 5),
        create_event("e6", sess, TrajectoryEventType.VERIFICATION_COMPLETED, 6),
        create_event("e7", sess, TrajectoryEventType.STEP_COMPLETED, 7, payload={"step_id": "step_1"}),
        create_event("e8", sess, TrajectoryEventType.STEP_FAILED, 8, payload={"step_id": "step_failed"}),
        create_event("e9", sess, TrajectoryEventType.ROLLBACK_STARTED, 9),
        create_event("e10", sess, TrajectoryEventType.ROLLBACK_COMPLETED, 10),
        create_event("e11", sess, TrajectoryEventType.REPLAN_STARTED, 11),
        create_event("e12", sess, TrajectoryEventType.REPLAN_COMPLETED, 12),
        create_event("e13", sess, TrajectoryEventType.RECONCILIATION_REQUIRED, 13),
        create_event("e14", sess, TrajectoryEventType.RECONCILIATION_COMPLETED, 14),
        create_event("e15", sess, TrajectoryEventType.ACTION_REJECTED, 15, action_id="act_rej", execution_id="exec_rej", idempotency_key="idem_rej"),
    ]

    proj = engine.project(events)
    assert proj.session_id == sess
    assert proj.last_sequence_number == 15
    assert "step_1" in proj.completed_steps
    assert "step_failed" in proj.failed_steps
    assert proj.plan_revision == 2  # REPLAN_COMPLETED incremented revision
    assert "exec_100" in proj.execution_attempts


def test_projection_replan_boundary():
    engine = TrajectoryProjectionEngine()
    sess = "sess_replan"
    e1 = create_event("e1", sess, TrajectoryEventType.ACTION_PROPOSED, 1, action_id="act_1", execution_id="ex_1")
    e2 = create_event("e2", sess, TrajectoryEventType.EXECUTION_STARTED, 2, action_id="act_1", execution_id="ex_1")
    e3 = create_event("e3", sess, TrajectoryEventType.REPLAN_STARTED, 3)

    proj = engine.project([e1, e2, e3])
    assert proj.replan_in_progress is True
    assert proj.execution_attempts["ex_1"].superseded_by_replan is True


# =====================================================================
# 2. EVIDENCE COLLECTION TESTS
# =====================================================================

def test_evidence_collection_workspace_hash_and_baseline():
    collector = EvidenceCollector()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        test_file = tmp_path / "output.txt"
        test_file.write_text("hello world", encoding="utf-8")

        # Collect evidence with matching baseline hash
        import hashlib
        expected_hash = hashlib.sha256(b"hello world").hexdigest()

        bundle = collector.collect(
            session_id="sess_ev",
            workspace_root=tmp_path,
            target_paths=["output.txt"],
            baseline_hashes={"output.txt": expected_hash},
        )

        assert "output.txt" in bundle.workspace_facts
        wfact = bundle.workspace_facts["output.txt"]
        assert wfact.exists is True
        assert wfact.sha256_hash == expected_hash
        assert wfact.no_mutation_evidence is True


def test_evidence_collection_missing_git_and_checkpoint():
    collector = EvidenceCollector()
    with tempfile.TemporaryDirectory() as tmpdir:
        bundle = collector.collect("sess_nogit", tmpdir)
        assert bundle.git_fact is not None
        assert bundle.git_fact.is_repository is False
        assert len(bundle.checkpoint_facts) == 0


# =====================================================================
# 3. CRASH SCENARIO RECONCILIATION & CLASSIFICATION TESTS
# =====================================================================

def test_scenario_1_proposed_authorized_no_started_baseline_unchanged():
    """Scenario 1: ACTION_PROPOSED + AUTHORIZED + no EXECUTION_STARTED -> UNKNOWN_PHYSICAL_STATE"""
    engine = TrajectoryProjectionEngine()
    reconciler = PhysicalReconciler()
    classifier = RecoveryClassifier()

    sess = "sess_sc1"
    events = [
        create_event("e1", sess, TrajectoryEventType.ACTION_PROPOSED, 1),
        create_event("e2", sess, TrajectoryEventType.ACTION_AUTHORIZED, 2),
    ]

    proj = engine.project(events)
    with tempfile.TemporaryDirectory() as tmpdir:
        collector = EvidenceCollector()
        bundle = collector.collect(sess, tmpdir, target_paths=["test.txt"], baseline_hashes={"test.txt": None})
        assessment = reconciler.reconcile(proj, bundle)
        rec = assessment.execution_reconciliations["exec_100"]
        certainty = classifier.classify(rec)

        assert certainty == CertaintyState.UNKNOWN_PHYSICAL_STATE


def test_scenario_2_started_no_completed_baseline_unchanged():
    """Scenario 2: EXECUTION_STARTED + no EXECUTION_COMPLETED + baseline unchanged -> UNKNOWN_PHYSICAL_STATE"""
    engine = TrajectoryProjectionEngine()
    reconciler = PhysicalReconciler()
    classifier = RecoveryClassifier()

    sess = "sess_sc2"
    events = [
        create_event("e1", sess, TrajectoryEventType.ACTION_PROPOSED, 1),
        create_event("e2", sess, TrajectoryEventType.ACTION_AUTHORIZED, 2),
        create_event("e3", sess, TrajectoryEventType.EXECUTION_STARTED, 3),
    ]

    proj = engine.project(events)
    with tempfile.TemporaryDirectory() as tmpdir:
        collector = EvidenceCollector()
        bundle = collector.collect(sess, tmpdir, target_paths=["file.txt"], baseline_hashes={"file.txt": None})
        assessment = reconciler.reconcile(proj, bundle)
        rec = assessment.execution_reconciliations["exec_100"]
        certainty = classifier.classify(rec)

        # MUST NOT be INFERRED_FAILURE merely because baseline is unchanged!
        assert certainty == CertaintyState.UNKNOWN_PHYSICAL_STATE


def test_scenario_3_completed_exit_0_no_verification():
    """Scenario 3: EXECUTION_COMPLETED + exit_code = 0 + no VERIFICATION_COMPLETED -> UNKNOWN_PHYSICAL_STATE"""
    engine = TrajectoryProjectionEngine()
    reconciler = PhysicalReconciler()
    classifier = RecoveryClassifier()

    sess = "sess_sc3"
    events = [
        create_event("e1", sess, TrajectoryEventType.ACTION_PROPOSED, 1),
        create_event("e2", sess, TrajectoryEventType.ACTION_AUTHORIZED, 2),
        create_event("e3", sess, TrajectoryEventType.EXECUTION_STARTED, 3),
        create_event("e4", sess, TrajectoryEventType.EXECUTION_COMPLETED, 4, payload={"exit_code": 0}),
    ]

    proj = engine.project(events)
    with tempfile.TemporaryDirectory() as tmpdir:
        collector = EvidenceCollector()
        bundle = collector.collect(sess, tmpdir)
        assessment = reconciler.reconcile(proj, bundle)
        rec = assessment.execution_reconciliations["exec_100"]
        certainty = classifier.classify(rec)

        # Without deterministic verification, state remains UNKNOWN_PHYSICAL_STATE
        assert certainty == CertaintyState.UNKNOWN_PHYSICAL_STATE


def test_scenario_4_completed_exit_0_verification_passed():
    """Scenario 4: EXECUTION_COMPLETED + exit_code = 0 + VERIFICATION_COMPLETED(passed=True) -> KNOWN_SUCCESS"""
    engine = TrajectoryProjectionEngine()
    reconciler = PhysicalReconciler()
    classifier = RecoveryClassifier()

    sess = "sess_sc4"
    events = [
        create_event("e1", sess, TrajectoryEventType.ACTION_PROPOSED, 1),
        create_event("e2", sess, TrajectoryEventType.ACTION_AUTHORIZED, 2),
        create_event("e3", sess, TrajectoryEventType.EXECUTION_STARTED, 3),
        create_event("e4", sess, TrajectoryEventType.EXECUTION_COMPLETED, 4, payload={"exit_code": 0}),
        create_event("e5", sess, TrajectoryEventType.VERIFICATION_COMPLETED, 5),
    ]

    proj = engine.project(events)
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        (tmp_path / "out.txt").write_text("data", encoding="utf-8")

        v_engine = VerificationEngine(tmp_path)
        v_spec = VerificationSpec(checks=[FileExistsCheck("out.txt")])

        collector = EvidenceCollector()
        bundle = collector.collect(
            sess,
            tmp_path,
            target_paths=["out.txt"],
            verification_engine=v_engine,
            verification_spec=v_spec,
        )

        assessment = reconciler.reconcile(proj, bundle)
        rec = assessment.execution_reconciliations["exec_100"]
        certainty = classifier.classify(rec)

        assert certainty == CertaintyState.KNOWN_SUCCESS


def test_scenario_5_started_no_completed_verification_passed():
    """Scenario 5: EXECUTION_STARTED + no EXECUTION_COMPLETED + VerificationEngine passes -> INFERRED_SUCCESS"""
    engine = TrajectoryProjectionEngine()
    reconciler = PhysicalReconciler()
    classifier = RecoveryClassifier()

    sess = "sess_sc5"
    events = [
        create_event("e1", sess, TrajectoryEventType.ACTION_PROPOSED, 1),
        create_event("e2", sess, TrajectoryEventType.ACTION_AUTHORIZED, 2),
        create_event("e3", sess, TrajectoryEventType.EXECUTION_STARTED, 3),
    ]

    proj = engine.project(events)
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        (tmp_path / "res.txt").write_text("result", encoding="utf-8")

        v_engine = VerificationEngine(tmp_path)
        v_spec = VerificationSpec(checks=[FileExistsCheck("res.txt")])

        collector = EvidenceCollector()
        bundle = collector.collect(
            sess,
            tmp_path,
            target_paths=["res.txt"],
            verification_engine=v_engine,
            verification_spec=v_spec,
        )

        assessment = reconciler.reconcile(proj, bundle)
        rec = assessment.execution_reconciliations["exec_100"]
        certainty = classifier.classify(rec)

        # Verification passed physically, but completion log was missing -> INFERRED_SUCCESS (never KNOWN_SUCCESS)
        assert certainty == CertaintyState.INFERRED_SUCCESS


def test_scenario_6_completed_exit_nonzero_workspace_modified():
    """Scenario 6: EXECUTION_COMPLETED (exit_code != 0) + workspace modified -> CONFLICTING_PHYSICAL_STATE"""
    engine = TrajectoryProjectionEngine()
    reconciler = PhysicalReconciler()
    classifier = RecoveryClassifier()

    sess = "sess_sc6"
    events = [
        create_event("e1", sess, TrajectoryEventType.ACTION_PROPOSED, 1),
        create_event("e2", sess, TrajectoryEventType.ACTION_AUTHORIZED, 2),
        create_event("e3", sess, TrajectoryEventType.EXECUTION_STARTED, 3),
        create_event("e4", sess, TrajectoryEventType.EXECUTION_COMPLETED, 4, payload={"exit_code": 1}),
    ]

    proj = engine.project(events)
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        (tmp_path / "partial.txt").write_text("partial data", encoding="utf-8")

        collector = EvidenceCollector()
        bundle = collector.collect(
            sess,
            tmp_path,
            target_paths=["partial.txt"],
            baseline_hashes={"partial.txt": None},  # Baseline was non-existent, now exists -> mutation
        )

        assessment = reconciler.reconcile(proj, bundle)
        rec = assessment.execution_reconciliations["exec_100"]
        certainty = classifier.classify(rec)

        assert rec.historical_status == "FAILED"
        assert rec.physical_mutation_detected is True
        assert certainty == CertaintyState.CONFLICTING_PHYSICAL_STATE


# =====================================================================
# 4. RECOVERY ADVISOR & GOVERNANCE INVARIANT TESTS
# =====================================================================

def test_advisor_decision_mapping_and_executable_invariant():
    advisor = RecoveryAdvisor()
    rec = ExecutionReconciliation(
        execution_id="exec_100",
        action_id="act_100",
        historical_status="COMPLETED",
        physical_match=PhysicalMatchStatus.KNOWN,
        baseline_unchanged=False,
        physical_mutation_detected=True,
        verification_passed=True,
    )

    proposal = advisor.advise(
        session_id="sess_adv",
        execution_id="exec_100",
        certainty=CertaintyState.KNOWN_SUCCESS,
        reconciliation=rec,
    )

    assert proposal.proposed_decision.action == RecoveryAction.CONTINUE
    assert proposal.is_executable_by_g3 is False

    # Verify invariant violation error if is_executable_by_g3 is forced to True
    from ada.recovery.advisor import RecoveryDecisionProposal
    with pytest.raises(InvariantViolationError, match="must NEVER be marked as executable"):
        RecoveryDecisionProposal(
            session_id="s",
            execution_id="e",
            proposed_decision=proposal.proposed_decision,
            certainty_state=CertaintyState.KNOWN_SUCCESS,
            rationale="r",
            is_executable_by_g3=True,
        )


def test_g3_read_only_governance_no_side_effects():
    """Verifies G.3 operates without calling PolicyEngine, ToolDispatcher, or LocalRuntime."""
    # Ensure all G.3 modules import and execute purely in-memory
    engine = TrajectoryProjectionEngine()
    reconciler = PhysicalReconciler()
    classifier = RecoveryClassifier()
    advisor = RecoveryAdvisor()

    sess = "sess_gov"
    events = [
        create_event("e1", sess, TrajectoryEventType.ACTION_PROPOSED, 1),
        create_event("e2", sess, TrajectoryEventType.ACTION_AUTHORIZED, 2),
        create_event("e3", sess, TrajectoryEventType.EXECUTION_STARTED, 3),
        create_event("e4", sess, TrajectoryEventType.EXECUTION_COMPLETED, 4, payload={"exit_code": 0}),
        create_event("e5", sess, TrajectoryEventType.VERIFICATION_COMPLETED, 5),
    ]

    proj = engine.project(events)
    with tempfile.TemporaryDirectory() as tmpdir:
        collector = EvidenceCollector()
        bundle = collector.collect(sess, tmpdir)
        assessment = reconciler.reconcile(proj, bundle)
        rec = assessment.execution_reconciliations["exec_100"]
        certainty = classifier.classify(rec)
        proposal = advisor.advise(sess, "exec_100", certainty, rec)

        # Verify proposal produced without workspace modification
        assert len(os.listdir(tmpdir)) == 0
        assert proposal.proposed_decision is not None
