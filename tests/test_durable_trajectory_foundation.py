import concurrent.futures
import tempfile
import uuid
from pathlib import Path

import pytest

from ada.core.models import (
    CausalViolationError,
    CertaintyState,
    ExecutionAttempt,
    ReconciliationResult,
    RecoveryAction,
    RecoveryDecision,
    TrajectoryEvent,
    TrajectoryEventType,
    build_idempotency_key,
    canonicalize_payload,
    compute_semantic_payload_hash,
    prepare_observation_payload,
)
from ada.sessions.sqlite import SQLiteSessionStore


# ============================================================================
# 1. Domain Model & Helper Unit Tests
# ============================================================================


def test_recovery_action_exact_contract():
    """Verify RecoveryAction has exact contractual member names and values."""
    expected_members = {
        "CONTINUE": "CONTINUE",
        "RETRY": "RETRY",
        "ROLLBACK": "ROLLBACK",
        "REPLAN": "REPLAN",
        "RECONCILE": "RECONCILE",
        "WAIT": "WAIT",
        "HUMAN_INTERVENTION": "HUMAN_INTERVENTION",
    }
    actual_members = {act.name: act.value for act in RecoveryAction}
    assert actual_members == expected_members
    assert hasattr(RecoveryAction, "RECONCILE")
    assert not hasattr(RecoveryAction, "RECONCILIATION")
    assert RecoveryAction.RECONCILE.name == "RECONCILE"
    assert RecoveryAction.RECONCILE.value == "RECONCILE"


def test_canonicalize_payload_and_semantic_hash():
    """FIX #2: Verify canonical payload key sorting and deterministic hashing."""
    p1 = {"b": 2, "a": 1, "nested": {"z": 100, "a": 50}}
    p2 = {"a": 1, "b": 2, "nested": {"a": 50, "z": 100}}

    bytes1 = canonicalize_payload(p1)
    bytes2 = canonicalize_payload(p2)
    assert bytes1 == bytes2

    h1 = compute_semantic_payload_hash(p1)
    h2 = compute_semantic_payload_hash(p2)
    assert h1 == h2


def test_build_idempotency_key_helper():
    """FIX #3: Verify build_idempotency_key helper is deterministic."""
    sess_id = "sess_123"
    etype = TrajectoryEventType.EXECUTION_STARTED
    root_id = "evt_root_1"
    payload = {"path": "main.py", "b": 2, "a": 1}

    k1 = build_idempotency_key(sess_id, etype, root_id, payload)
    k2 = build_idempotency_key(sess_id, etype, root_id, {"a": 1, "b": 2, "path": "main.py"})

    assert k1 == k2
    assert isinstance(k1, str)
    assert len(k1) == 64  # SHA-256 hex string


def test_prepare_observation_payload_security():
    """FIX #5: Verify observation payload sanitization, hashing before truncation, and 20k character limit."""
    raw_stdout = "sk-1234567890123456789012345 " + ("A" * 25000)
    raw_stderr = "password: secret_password_123 " + ("B" * 25000)

    obs = prepare_observation_payload(raw_stdout, raw_stderr, exit_code=0, max_len=20000)

    # 1. Verify secrets are sanitized
    assert "sk-1234567890123456789012345" not in obs["truncated_stdout"]
    assert "[REDACTED_TOKEN]" in obs["truncated_stdout"]
    assert "secret_password_123" not in obs["truncated_stderr"]

    # 2. Verify outputs are truncated to 20,000 characters
    assert len(obs["truncated_stdout"]) == 20000
    assert len(obs["truncated_stderr"]) == 20000
    assert obs["is_stdout_truncated"] is True
    assert obs["is_stderr_truncated"] is True

    # 3. Verify hashes represent the FULL SANITIZED output (not truncated output)
    import hashlib
    from ada.security.sanitizer import sanitize_output
    san_stdout, _ = sanitize_output(raw_stdout)
    expected_full_hash = hashlib.sha256(san_stdout.encode("utf-8")).hexdigest()
    assert obs["stdout_hash"] == expected_full_hash


def test_execution_attempt_domain_model():
    exec_id = f"exec_{uuid.uuid4().hex[:8]}"
    sess_id = f"sess_{uuid.uuid4().hex[:8]}"
    req_id = f"req_{uuid.uuid4().hex[:8]}"

    attempt = ExecutionAttempt(
        execution_id=exec_id,
        session_id=sess_id,
        intent_id="intent_1",
        plan_id="plan_1",
        step_id="step_1",
        action_id="action_1",
        approved_request_id=req_id,
        status="AUTHORIZED",
    )

    assert attempt.execution_id == exec_id
    assert attempt.approved_request_id == req_id
    assert attempt.status == "AUTHORIZED"

    d = attempt.to_dict()
    assert d["execution_id"] == exec_id
    assert d["approved_request_id"] == req_id

    rehydrated = ExecutionAttempt.from_dict(d)
    assert rehydrated.execution_id == exec_id
    assert rehydrated.approved_request_id == req_id
    assert rehydrated.status == "AUTHORIZED"


def test_execution_attempt_requires_approved_request_id():
    with pytest.raises(ValueError, match="approved_request_id is required"):
        ExecutionAttempt(
            execution_id="exec_1",
            session_id="sess_1",
            intent_id="intent_1",
            plan_id="plan_1",
            step_id="step_1",
            action_id="action_1",
            approved_request_id="",
        )


def test_trajectory_event_pre_execution_invariants():
    evt_id = f"evt_{uuid.uuid4().hex[:8]}"
    sess_id = f"sess_{uuid.uuid4().hex[:8]}"

    proposed = TrajectoryEvent(
        event_id=evt_id,
        session_id=sess_id,
        action_id="act_1",
        execution_id=None,
        sequence_number=1,
        causal_parent_id=None,
        causal_root_id=evt_id,
        event_type=TrajectoryEventType.ACTION_PROPOSED,
        idempotency_key=f"idemp_{evt_id}",
        payload={"tool_name": "read_files"},
    )
    assert proposed.execution_id is None
    assert proposed.causal_parent_id is None

    with pytest.raises(ValueError, match="execution_id must be None"):
        TrajectoryEvent(
            event_id=f"evt_{uuid.uuid4().hex[:8]}",
            session_id=sess_id,
            action_id="act_1",
            execution_id="exec_1",
            sequence_number=1,
            causal_parent_id=None,
            causal_root_id=evt_id,
            event_type=TrajectoryEventType.ACTION_PROPOSED,
            idempotency_key="idemp_bad",
        )

    with pytest.raises(ValueError, match="causal_parent_id must be None"):
        TrajectoryEvent(
            event_id=f"evt_{uuid.uuid4().hex[:8]}",
            session_id=sess_id,
            action_id="act_1",
            execution_id=None,
            sequence_number=1,
            causal_parent_id="parent_evt",
            causal_root_id=evt_id,
            event_type=TrajectoryEventType.ACTION_PROPOSED,
            idempotency_key="idemp_bad2",
        )


def test_trajectory_event_execution_invariants():
    sess_id = f"sess_{uuid.uuid4().hex[:8]}"
    root_id = f"evt_{uuid.uuid4().hex[:8]}"

    exec_started = TrajectoryEvent(
        event_id=f"evt_{uuid.uuid4().hex[:8]}",
        session_id=sess_id,
        action_id="act_1",
        execution_id="exec_1",
        sequence_number=2,
        causal_parent_id=root_id,
        causal_root_id=root_id,
        event_type=TrajectoryEventType.EXECUTION_STARTED,
        idempotency_key=f"idemp_exec_{uuid.uuid4().hex[:4]}",
    )
    assert exec_started.execution_id == "exec_1"

    with pytest.raises(ValueError, match="execution_id is required"):
        TrajectoryEvent(
            event_id=f"evt_{uuid.uuid4().hex[:8]}",
            session_id=sess_id,
            action_id="act_1",
            execution_id=None,
            sequence_number=2,
            causal_parent_id=root_id,
            causal_root_id=root_id,
            event_type=TrajectoryEventType.EXECUTION_STARTED,
            idempotency_key="idemp_bad3",
        )


def test_reconciliation_result_and_recovery_decision():
    rec_res = ReconciliationResult(
        execution_id="exec_123",
        certainty=CertaintyState.UNKNOWN_PHYSICAL_STATE,
        evidence_summary={"checkpoint_exists": True},
        detected_conflicts=["interrupted_before_completion"],
    )
    rec_dict = rec_res.to_dict()
    assert rec_dict["certainty"] == "UNKNOWN_PHYSICAL_STATE"
    rec_hydrated = ReconciliationResult.from_dict(rec_dict)
    assert rec_hydrated.certainty == CertaintyState.UNKNOWN_PHYSICAL_STATE

    dec = RecoveryDecision(
        action=RecoveryAction.RECONCILE,
        rationale="Checkpoint intact; physical state ambiguous",
        requires_reauthorization=True,
    )
    dec_dict = dec.to_dict()
    assert dec_dict["action"] == "RECONCILE"
    dec_hydrated = RecoveryDecision.from_dict(dec_dict)
    assert dec_hydrated.action == RecoveryAction.RECONCILE


# ============================================================================
# 2. SQLite Foundation & Persistence Tests
# ============================================================================


@pytest.fixture
def store(tmp_path: Path) -> SQLiteSessionStore:
    db_path = tmp_path / "sessions.db"
    return SQLiteSessionStore(db_path)


def test_execution_attempt_persistence(store: SQLiteSessionStore):
    exec_id = f"exec_{uuid.uuid4().hex[:8]}"
    sess_id = f"sess_{uuid.uuid4().hex[:8]}"
    req_id = f"req_{uuid.uuid4().hex[:8]}"

    attempt = ExecutionAttempt(
        execution_id=exec_id,
        session_id=sess_id,
        intent_id="intent_1",
        plan_id="plan_1",
        step_id="step_1",
        action_id="action_1",
        approved_request_id=req_id,
        status="PENDING",
    )

    store.save_execution_attempt(attempt)

    loaded = store.get_execution_attempt(exec_id)
    assert loaded is not None
    assert loaded.execution_id == exec_id
    assert loaded.approved_request_id == req_id
    assert loaded.status == "PENDING"

    store.update_execution_attempt_status(exec_id, "COMPLETED")
    updated = store.get_execution_attempt(exec_id)
    assert updated is not None
    assert updated.status == "COMPLETED"

    attempts = store.list_execution_attempts(sess_id)
    assert len(attempts) == 1
    assert attempts[0].execution_id == exec_id


def test_trajectory_event_persistence_and_monotonic_ordering(store: SQLiteSessionStore):
    sess_id = f"sess_{uuid.uuid4().hex[:8]}"
    root_evt_id = f"evt_{uuid.uuid4().hex[:8]}"

    e1 = TrajectoryEvent(
        event_id=root_evt_id,
        session_id=sess_id,
        action_id="act_1",
        execution_id=None,
        sequence_number=0,
        causal_parent_id=None,
        causal_root_id=root_evt_id,
        event_type=TrajectoryEventType.ACTION_PROPOSED,
        idempotency_key=f"idemp_1_{uuid.uuid4().hex[:4]}",
    )
    p1 = store.append_trajectory_event(e1)
    assert p1.sequence_number == 1

    exec_id = f"exec_{uuid.uuid4().hex[:8]}"
    e2 = TrajectoryEvent(
        event_id=f"evt_{uuid.uuid4().hex[:8]}",
        session_id=sess_id,
        action_id="act_1",
        execution_id=exec_id,
        sequence_number=0,
        causal_parent_id=root_evt_id,
        causal_root_id=root_evt_id,
        event_type=TrajectoryEventType.EXECUTION_STARTED,
        idempotency_key=f"idemp_2_{uuid.uuid4().hex[:4]}",
    )
    p2 = store.append_trajectory_event(e2)
    assert p2.sequence_number == 2

    e3 = TrajectoryEvent(
        event_id=f"evt_{uuid.uuid4().hex[:8]}",
        session_id=sess_id,
        action_id="act_1",
        execution_id=exec_id,
        sequence_number=0,
        causal_parent_id=e2.event_id,
        causal_root_id=root_evt_id,
        event_type=TrajectoryEventType.EXECUTION_COMPLETED,
        idempotency_key=f"idemp_3_{uuid.uuid4().hex[:4]}",
    )
    p3 = store.append_trajectory_event(e3)
    assert p3.sequence_number == 3

    trajectory = store.get_trajectory(sess_id)
    assert len(trajectory) == 3
    assert [e.sequence_number for e in trajectory] == [1, 2, 3]
    assert trajectory[0].event_type == TrajectoryEventType.ACTION_PROPOSED
    assert trajectory[1].event_type == TrajectoryEventType.EXECUTION_STARTED
    assert trajectory[2].event_type == TrajectoryEventType.EXECUTION_COMPLETED


def test_sequence_per_session(store: SQLiteSessionStore):
    s1 = f"sess_A_{uuid.uuid4().hex[:4]}"
    s2 = f"sess_B_{uuid.uuid4().hex[:4]}"

    evt_a1 = TrajectoryEvent(
        event_id=f"evt_{uuid.uuid4().hex[:8]}",
        session_id=s1,
        action_id="act_a",
        execution_id=None,
        sequence_number=0,
        causal_parent_id=None,
        causal_root_id="root_a",
        event_type=TrajectoryEventType.ACTION_PROPOSED,
        idempotency_key="idemp_a1",
    )
    res_a1 = store.append_trajectory_event(evt_a1)

    evt_b1 = TrajectoryEvent(
        event_id=f"evt_{uuid.uuid4().hex[:8]}",
        session_id=s2,
        action_id="act_b",
        execution_id=None,
        sequence_number=0,
        causal_parent_id=None,
        causal_root_id="root_b",
        event_type=TrajectoryEventType.ACTION_PROPOSED,
        idempotency_key="idemp_b1",
    )
    res_b1 = store.append_trajectory_event(evt_b1)

    assert res_a1.sequence_number == 1
    assert res_b1.sequence_number == 1


def test_idempotency_key_ordering_independence(store: SQLiteSessionStore):
    """FIX #4 Case A: Payloads with different key ordering match idempotently."""
    sess_id = f"sess_{uuid.uuid4().hex[:8]}"
    root_id = f"evt_{uuid.uuid4().hex[:8]}"
    etype = TrajectoryEventType.ACTION_PROPOSED

    p1 = {"b": 2, "a": 1}
    p2 = {"a": 1, "b": 2}

    key = build_idempotency_key(sess_id, etype, root_id, p1)

    e1 = TrajectoryEvent(
        event_id=root_id,
        session_id=sess_id,
        action_id="act_1",
        execution_id=None,
        sequence_number=0,
        causal_parent_id=None,
        causal_root_id=root_id,
        event_type=etype,
        idempotency_key=key,
        payload=p1,
    )
    p_res1 = store.append_trajectory_event(e1)

    # Submit event with p2 (different dict key insertion order)
    e2 = TrajectoryEvent(
        event_id=root_id,
        session_id=sess_id,
        action_id="act_1",
        execution_id=None,
        sequence_number=0,
        causal_parent_id=None,
        causal_root_id=root_id,
        event_type=etype,
        idempotency_key=key,
        payload=p2,
    )
    p_res2 = store.append_trajectory_event(e2)

    assert p_res2.event_id == p_res1.event_id
    assert p_res2.sequence_number == p_res1.sequence_number


def test_idempotency_conflict_detection(store: SQLiteSessionStore):
    """FIX #4 Case B: Truly conflicting payload raises CausalViolationError."""
    sess_id = f"sess_{uuid.uuid4().hex[:8]}"
    root_id = f"evt_{uuid.uuid4().hex[:8]}"
    etype = TrajectoryEventType.ACTION_PROPOSED

    key = f"idemp_conflict_{uuid.uuid4().hex[:8]}"

    e1 = TrajectoryEvent(
        event_id=root_id,
        session_id=sess_id,
        action_id="act_1",
        execution_id=None,
        sequence_number=0,
        causal_parent_id=None,
        causal_root_id=root_id,
        event_type=etype,
        idempotency_key=key,
        payload={"path": "file1.py"},
    )
    store.append_trajectory_event(e1)

    e2 = TrajectoryEvent(
        event_id=f"evt_{uuid.uuid4().hex[:8]}",
        session_id=sess_id,
        action_id="act_1",
        execution_id=None,
        sequence_number=0,
        causal_parent_id=None,
        causal_root_id=root_id,
        event_type=etype,
        idempotency_key=key,
        payload={"path": "DIFFERENT.py"},
    )

    with pytest.raises(CausalViolationError, match="Idempotency conflict"):
        store.append_trajectory_event(e2)


def test_cross_session_idempotency(store: SQLiteSessionStore):
    """FIX #4 Case C: Same idempotency key in different sessions works independently."""
    s1 = f"sess_1_{uuid.uuid4().hex[:4]}"
    s2 = f"sess_2_{uuid.uuid4().hex[:4]}"
    key = "shared_idemp_key_123"

    e1 = TrajectoryEvent(
        event_id=f"evt_{uuid.uuid4().hex[:8]}",
        session_id=s1,
        action_id="act_1",
        execution_id=None,
        sequence_number=0,
        causal_parent_id=None,
        causal_root_id="root_1",
        event_type=TrajectoryEventType.ACTION_PROPOSED,
        idempotency_key=key,
        payload={"foo": "bar"},
    )
    p1 = store.append_trajectory_event(e1)

    e2 = TrajectoryEvent(
        event_id=f"evt_{uuid.uuid4().hex[:8]}",
        session_id=s2,
        action_id="act_1",
        execution_id=None,
        sequence_number=0,
        causal_parent_id=None,
        causal_root_id="root_2",
        event_type=TrajectoryEventType.ACTION_PROPOSED,
        idempotency_key=key,
        payload={"foo": "bar"},
    )
    p2 = store.append_trajectory_event(e2)

    assert p1.session_id == s1
    assert p2.session_id == s2
    assert p1.event_id != p2.event_id


def test_duplicate_reemission_does_not_consume_sequence(store: SQLiteSessionStore):
    """FIX #4 Case D: Identical re-emission returns existing event without consuming sequence_number."""
    sess_id = f"sess_{uuid.uuid4().hex[:8]}"
    root_id = f"evt_{uuid.uuid4().hex[:8]}"
    key = f"idemp_{uuid.uuid4().hex[:8]}"

    e1 = TrajectoryEvent(
        event_id=root_id,
        session_id=sess_id,
        action_id="act_1",
        execution_id=None,
        sequence_number=0,
        causal_parent_id=None,
        causal_root_id=root_id,
        event_type=TrajectoryEventType.ACTION_PROPOSED,
        idempotency_key=key,
        payload={"x": 10},
    )
    r1 = store.append_trajectory_event(e1)
    assert r1.sequence_number == 1

    # Second event in session
    e2 = TrajectoryEvent(
        event_id=f"evt_2_{uuid.uuid4().hex[:4]}",
        session_id=sess_id,
        action_id="act_1",
        execution_id="exec_1",
        sequence_number=0,
        causal_parent_id=root_id,
        causal_root_id=root_id,
        event_type=TrajectoryEventType.EXECUTION_STARTED,
        idempotency_key=f"idemp_2_{uuid.uuid4().hex[:4]}",
        payload={"x": 20},
    )
    r2 = store.append_trajectory_event(e2)
    assert r2.sequence_number == 2

    # Re-emit e1 identically
    r1_reemit = store.append_trajectory_event(e1)
    assert r1_reemit.sequence_number == 1
    assert r1_reemit.event_id == r1.event_id

    # Append a new 3rd event
    e3 = TrajectoryEvent(
        event_id=f"evt_3_{uuid.uuid4().hex[:4]}",
        session_id=sess_id,
        action_id="act_1",
        execution_id="exec_1",
        sequence_number=0,
        causal_parent_id=r2.event_id,
        causal_root_id=root_id,
        event_type=TrajectoryEventType.EXECUTION_COMPLETED,
        idempotency_key=f"idemp_3_{uuid.uuid4().hex[:4]}",
        payload={"x": 30},
    )
    r3 = store.append_trajectory_event(e3)
    assert r3.sequence_number == 3

    trajectory = store.get_trajectory(sess_id)
    assert len(trajectory) == 3
    assert [e.sequence_number for e in trajectory] == [1, 2, 3]


def test_historical_retention_and_archive(store: SQLiteSessionStore):
    sess_id = f"sess_{uuid.uuid4().hex[:8]}"
    evt_id = f"evt_{uuid.uuid4().hex[:8]}"

    event = TrajectoryEvent(
        event_id=evt_id,
        session_id=sess_id,
        action_id="act_1",
        execution_id=None,
        sequence_number=0,
        causal_parent_id=None,
        causal_root_id=evt_id,
        event_type=TrajectoryEventType.ACTION_PROPOSED,
        idempotency_key=f"idemp_{uuid.uuid4().hex[:8]}",
    )
    store.append_trajectory_event(event)

    store.archive_session(sess_id)

    trajectory = store.get_trajectory(sess_id)
    assert len(trajectory) == 1
    assert trajectory[0].event_id == evt_id


# ============================================================================
# 3. Concurrency Tests
# ============================================================================


def test_concurrent_writes_same_session(store: SQLiteSessionStore):
    sess_id = f"sess_concurrent_{uuid.uuid4().hex[:8]}"
    root_id = f"root_{uuid.uuid4().hex[:8]}"
    num_events = 20

    def append_worker(i: int):
        evt = TrajectoryEvent(
            event_id=f"evt_conc_{i}_{uuid.uuid4().hex[:4]}",
            session_id=sess_id,
            action_id=f"act_{i}",
            execution_id=f"exec_{i}",
            sequence_number=0,
            causal_parent_id=root_id,
            causal_root_id=root_id,
            event_type=TrajectoryEventType.EXECUTION_STARTED,
            idempotency_key=f"idemp_conc_{i}",
            payload={"thread_idx": i},
        )
        return store.append_trajectory_event(evt)

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
        futures = [executor.submit(append_worker, i) for i in range(num_events)]
        results = [f.result() for f in concurrent.futures.as_completed(futures)]

    trajectory = store.get_trajectory(sess_id)
    assert len(trajectory) == num_events

    seq_numbers = [e.sequence_number for e in trajectory]
    assert len(set(seq_numbers)) == num_events, "All sequence numbers must be distinct"
    assert seq_numbers == list(range(1, num_events + 1)), "Sequence numbers must be strictly 1..N"


# ============================================================================
# 4. Crash / Lost Response Test
# ============================================================================


def test_crash_lost_response_simulation(store: SQLiteSessionStore):
    sess_id = f"sess_crash_{uuid.uuid4().hex[:8]}"
    root_id = f"root_{uuid.uuid4().hex[:8]}"
    exec_id = f"exec_{uuid.uuid4().hex[:8]}"
    idemp_key = f"idemp_crash_{uuid.uuid4().hex[:8]}"

    event = TrajectoryEvent(
        event_id=f"evt_crash_{uuid.uuid4().hex[:4]}",
        session_id=sess_id,
        action_id="act_1",
        execution_id=exec_id,
        sequence_number=0,
        causal_parent_id=root_id,
        causal_root_id=root_id,
        event_type=TrajectoryEventType.EXECUTION_STARTED,
        idempotency_key=idemp_key,
        payload={"checkpoint_id": "ckpt_123"},
    )

    persisted_1 = store.append_trajectory_event(event)
    assert persisted_1.sequence_number == 1

    persisted_2 = store.append_trajectory_event(event)

    assert persisted_2.event_id == persisted_1.event_id
    assert persisted_2.sequence_number == 1

    trajectory = store.get_trajectory(sess_id)
    assert len(trajectory) == 1
    assert trajectory[0].event_id == persisted_1.event_id


# ============================================================================
# 5. G.4 Trajectory Events Verification (Phase 1)
# ============================================================================


def test_g4_trajectory_events_serialization_and_persistence(store: SQLiteSessionStore):
    """
    Phase 1 Test: Verifies that all 6 G.4 trajectory event types exist,
    can be serialized, deserialized, and persisted to SQLite without schema changes.
    """
    g4_events = [
        TrajectoryEventType.ROLLBACK_STARTED,
        TrajectoryEventType.ROLLBACK_COMPLETED,
        TrajectoryEventType.REPLAN_STARTED,
        TrajectoryEventType.REPLAN_COMPLETED,
        TrajectoryEventType.RECONCILIATION_REQUIRED,
        TrajectoryEventType.RECONCILIATION_COMPLETED,
    ]

    sess_id = f"sess_g4_events_{uuid.uuid4().hex[:8]}"
    root_id = f"evt_root_{uuid.uuid4().hex[:8]}"
    prev_id = root_id

    for idx, etype in enumerate(g4_events):
        evt_id = f"evt_g4_{idx}_{uuid.uuid4().hex[:4]}"
        evt = TrajectoryEvent(
            event_id=evt_id,
            session_id=sess_id,
            action_id=f"act_g4_{idx}",
            execution_id=f"exec_g4_{idx}",
            sequence_number=0,
            causal_parent_id=prev_id,
            causal_root_id=root_id,
            event_type=etype,
            idempotency_key=f"idemp_g4_{idx}",
            payload={"g4_phase": 1, "event_name": etype.value},
        )
        
        # Test to_dict / from_dict
        d = evt.to_dict()
        assert d["event_type"] == etype.value
        reconstructed = TrajectoryEvent.from_dict(d)
        assert reconstructed.event_type == etype

        # Test SQLite persistence
        persisted = store.append_trajectory_event(evt)
        assert persisted.sequence_number == idx + 1
        assert persisted.event_type == etype
        prev_id = evt_id

    # Retrieve trajectory from SQLite
    trajectory = store.get_trajectory(sess_id)
    assert len(trajectory) == 6
    assert [e.event_type for e in trajectory] == g4_events

