"""
A.2.3-B.2 SQLite Persistence & Security Boundary Test Suite.
Verifies durable storage of ExecutionIntent and StructuredPlan, canonical intent linkage,
no scope persistence, schema migrations, and corrupt data safety.
"""

import json
import sqlite3
import pytest
from pathlib import Path

from ada.domain.intent import ExecutionIntent, IntentMode
from ada.domain.plan import StructuredPlan, PlanStep, PlanState
from ada.domain.session import SessionState
from ada.planning.validator import PlanValidator
from ada.sessions.models import Session
from ada.sessions.sqlite import SQLiteSessionStore


def test_01_intent_round_trip(tmp_path: Path) -> None:
    """Test 1 — ExecutionIntent serialization and deserialization via SQLite."""
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    intent = ExecutionIntent.mutation_gated(
        target_paths=("src/", "tests/"),
        test_allowed=True,
        intent_id="I1_test",
    )
    session = Session("session_intent_1")
    session.state.execution_intent = intent
    store.save(session)

    loaded = store.load("session_intent_1")
    assert loaded is not None
    loaded_intent = loaded.state.execution_intent
    assert loaded_intent is not None
    assert loaded_intent.intent_id == "I1_test"
    assert loaded_intent.mode == IntentMode.MUTATION_GATED
    assert loaded_intent.read_only is False
    assert loaded_intent.mutation_allowed is True
    assert loaded_intent.approval_required is True
    assert loaded_intent.target_paths == ("src/", "tests/")


def test_02_plan_round_trip(tmp_path: Path) -> None:
    """Test 2 — StructuredPlan serialization and deserialization via SQLite."""
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    step = PlanStep(
        id="step_1",
        objective="Run diagnostics",
        allowed_tools=["read_files"],
        affected_paths=["src/main.py"],
    )
    plan = StructuredPlan.create(
        goal="Diagnose system",
        steps=[step],
        plan_id="P1_test",
        intent_id="I1_test",
    )
    session = Session("session_plan_1")
    session.state.active_plan = plan
    store.save(session)

    loaded = store.load("session_plan_1")
    assert loaded is not None
    loaded_plan = loaded.state.active_plan
    assert loaded_plan is not None
    assert loaded_plan.plan_id == "P1_test"
    assert loaded_plan.intent_id == "I1_test"
    assert loaded_plan.goal == "Diagnose system"
    assert loaded_plan.revision == 0
    assert len(loaded_plan.steps) == 1
    assert loaded_plan.steps[0].id == "step_1"
    assert loaded_plan.steps[0].allowed_tools == ["read_files"]


def test_03_intent_plan_identity_preserved(tmp_path: Path) -> None:
    """Test 3 — Relationship active_plan.intent_id == execution_intent.intent_id preserved."""
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    intent = ExecutionIntent.mutation_gated(intent_id="I_MATCH")
    step = PlanStep(id="s1", objective="Obj")
    plan = StructuredPlan.create(
        goal="Goal",
        steps=[step],
        plan_id="P_MATCH",
        intent_id="I_MATCH",
        execution_intent=intent,
    )
    session = Session("session_match_1")
    session.state.execution_intent = intent
    session.state.active_plan = plan
    store.save(session)

    loaded = store.load("session_match_1")
    assert loaded is not None
    loaded_plan = loaded.state.active_plan
    loaded_intent = loaded.state.execution_intent
    assert loaded_plan is not None
    assert loaded_intent is not None
    assert loaded_plan.intent_id == loaded_intent.intent_id == "I_MATCH"
    assert loaded_plan.execution_intent is not None
    assert loaded_plan.execution_intent.intent_id == "I_MATCH"


def test_04_legacy_session_compatibility(tmp_path: Path) -> None:
    """Test 4 — Legacy session database rows without metadata_json load successfully."""
    db_path = tmp_path / "sessions.sqlite3"
    db = sqlite3.connect(db_path)
    db.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, messages TEXT NOT NULL)")
    db.execute(
        "INSERT INTO sessions VALUES (?, ?)",
        ("legacy_s1", json.dumps([{"role": "user", "content": "hello legacy"}])),
    )
    db.commit()
    db.close()

    store = SQLiteSessionStore(db_path)
    loaded = store.load("legacy_s1")
    assert loaded is not None
    assert loaded.session_id == "legacy_s1"
    assert len(loaded.messages) == 1
    assert loaded.messages[0]["content"] == "hello legacy"
    assert loaded.state.active_plan is None
    assert loaded.state.execution_intent is None


def test_05_no_scope_persistence(tmp_path: Path) -> None:
    """Test 5 — Verify serialized metadata in SQLite does NOT contain AuthorizedPlanScope."""
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    intent = ExecutionIntent.mutation_gated(intent_id="I_SCOPE")
    step = PlanStep(id="s1", objective="Obj", allowed_tools=["read_files"], verification_criteria=["Verify file read"])
    plan = StructuredPlan.create(
        goal="Goal",
        steps=[step],
        plan_id="P_SCOPE",
        intent_id="I_SCOPE",
        execution_intent=intent,
    )
    validator = PlanValidator()
    scope = validator.authorize(plan, intent)

    session = Session("session_scope_1")
    session.state.execution_intent = intent
    session.state.active_plan = plan
    session.state.metadata["active_scope"] = scope.to_dict()
    session.state.metadata["authorized_plan_scope"] = scope
    store.save(session)

    # Directly query SQLite column
    db = sqlite3.connect(tmp_path / "sessions.sqlite3")
    row = db.execute("SELECT metadata_json FROM sessions WHERE id = 'session_scope_1'").fetchone()
    db.close()

    assert row is not None
    meta_raw = row[0]
    assert "authorized_tools" not in meta_raw
    assert "authorized_paths" not in meta_raw
    assert "max_steps_authorized" not in meta_raw
    assert "active_scope" not in meta_raw
    assert "authorized_plan_scope" not in meta_raw

    loaded = store.load("session_scope_1")
    assert loaded is not None
    assert "active_scope" not in loaded.state.metadata
    assert "authorized_plan_scope" not in loaded.state.metadata


def test_06_atomic_persistence(tmp_path: Path) -> None:
    """Test 6 — Messages and metadata_json are persisted together in a single statement."""
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    session = Session("session_atomic_1")
    session.messages = [{"role": "user", "content": "atomic test"}]
    session.state.execution_intent = ExecutionIntent.mutation_gated(intent_id="I_ATOMIC")
    store.save(session)

    db = sqlite3.connect(tmp_path / "sessions.sqlite3")
    row = db.execute("SELECT messages, metadata_json FROM sessions WHERE id = 'session_atomic_1'").fetchone()
    db.close()

    assert row is not None
    assert "atomic test" in row[0]
    assert "I_ATOMIC" in row[1]


def test_07_existing_metadata_preservation(tmp_path: Path) -> None:
    """Test 7 — Unrelated session metadata keys are preserved across save/load."""
    store = SQLiteSessionStore(tmp_path / "sessions.sqlite3")
    session = Session("session_meta_1")
    session.state.metadata["custom_setting"] = 42
    session.state.metadata["user_id"] = "usr_123"
    session.state.execution_intent = ExecutionIntent.mutation_gated(intent_id="I_META")
    store.save(session)

    loaded = store.load("session_meta_1")
    assert loaded is not None
    assert loaded.state.metadata.get("custom_setting") == 42
    assert loaded.state.metadata.get("user_id") == "usr_123"
    assert loaded.state.execution_intent is not None
    assert loaded.state.execution_intent.intent_id == "I_META"


def test_08_corrupt_metadata_handled_safely(tmp_path: Path) -> None:
    """Test 8 — Malformed metadata JSON does not crash loading or get parsed as execution state."""
    db_path = tmp_path / "sessions.sqlite3"
    store = SQLiteSessionStore(db_path)
    db = sqlite3.connect(db_path)
    db.execute(
        "INSERT OR REPLACE INTO sessions(id, messages, metadata_json) VALUES (?, ?, ?)",
        (
            "session_corrupt_1",
            json.dumps([{"role": "user", "content": "hi"}]),
            "{corrupt_json: invalid_data_structure...",
        ),
    )
    db.commit()
    db.close()

    loaded = store.load("session_corrupt_1")
    assert loaded is not None
    assert loaded.session_id == "session_corrupt_1"
    assert len(loaded.messages) == 1
    assert loaded.state.active_plan is None
    assert loaded.state.execution_intent is None
