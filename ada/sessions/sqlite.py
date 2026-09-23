import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

from ada.domain.intent import ExecutionIntent
from ada.domain.plan import StructuredPlan
from ada.domain.session import SessionState
from ada.sessions.models import Session


FORBIDDEN_SCOPE_KEYS = {
    "active_scope",
    "authorized_plan_scope",
    "authorized_scope",
    "authorized_tools",
    "authorized_paths",
    "max_steps_authorized",
    "authorized_at",
}


class SQLiteSessionStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path)
        try:
            db.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, messages TEXT NOT NULL)")
            cols = [row[1] for row in db.execute("PRAGMA table_info(sessions)").fetchall()]
            if "metadata_json" not in cols:
                db.execute("ALTER TABLE sessions ADD COLUMN metadata_json TEXT")
            db.commit()
        finally:
            db.close()

    def _prepare_metadata_for_storage(self, state: SessionState) -> Dict[str, Any]:
        """
        Prepares a JSON-serializable metadata dict from SessionState.
        Explicitly purges any runtime AuthorizedPlanScope to enforce authority boundaries.
        """
        raw_meta = dict(getattr(state, "metadata", {}) or {})

        # Strip forbidden authority keys
        meta = {k: v for k, v in raw_meta.items() if k not in FORBIDDEN_SCOPE_KEYS}

        # Handle ExecutionIntent
        intent_obj = getattr(state, "execution_intent", None) or meta.get("execution_intent")
        if isinstance(intent_obj, ExecutionIntent):
            meta["execution_intent"] = intent_obj.to_dict()
        elif isinstance(intent_obj, dict):
            try:
                meta["execution_intent"] = ExecutionIntent.from_dict(intent_obj).to_dict()
            except Exception:
                meta.pop("execution_intent", None)

        # Handle StructuredPlan
        plan_obj = getattr(state, "active_plan", None) or meta.get("active_plan")
        if isinstance(plan_obj, StructuredPlan):
            plan_dict = plan_obj.to_dict()
            # Canonical relationship: do NOT duplicate full ExecutionIntent inside plan dictionary in SQLite
            if "execution_intent" in plan_dict and "execution_intent" in meta:
                plan_dict.pop("execution_intent", None)
            meta["active_plan"] = plan_dict
        elif isinstance(plan_obj, dict):
            try:
                p_obj = StructuredPlan.from_dict(plan_obj)
                p_dict = p_obj.to_dict()
                if "execution_intent" in p_dict and "execution_intent" in meta:
                    p_dict.pop("execution_intent", None)
                meta["active_plan"] = p_dict
            except Exception:
                meta.pop("active_plan", None)

        # Final purge of forbidden scope keys inside nested dicts if any
        meta = {k: v for k, v in meta.items() if k not in FORBIDDEN_SCOPE_KEYS}
        return meta

    def save(self, session: Session) -> None:
        db = sqlite3.connect(self.path)
        try:
            state = getattr(session, "state", None)
            if state is not None:
                meta_dict = self._prepare_metadata_for_storage(state)
            else:
                meta_dict = {}

            meta_json = json.dumps(meta_dict) if meta_dict else None
            db.execute(
                "INSERT OR REPLACE INTO sessions(id, messages, metadata_json) VALUES (?, ?, ?)",
                (session.session_id, json.dumps(session.messages), meta_json),
            )
            db.commit()
        finally:
            db.close()

    def load(self, session_id: str) -> Session | None:
        db = sqlite3.connect(self.path)
        try:
            cols = [row[1] for row in db.execute("PRAGMA table_info(sessions)").fetchall()]
            has_metadata = "metadata_json" in cols
            if has_metadata:
                row = db.execute("SELECT messages, metadata_json FROM sessions WHERE id = ?", (session_id,)).fetchone()
            else:
                row = db.execute("SELECT messages FROM sessions WHERE id = ?", (session_id,)).fetchone()
        finally:
            db.close()

        if row is None:
            return None

        raw_messages = row[0]
        try:
            messages = json.loads(raw_messages) if raw_messages else []
        except Exception:
            messages = []

        meta_dict = {}
        if has_metadata and len(row) > 1 and row[1]:
            try:
                parsed = json.loads(row[1])
                if isinstance(parsed, dict):
                    meta_dict = parsed
            except Exception:
                meta_dict = {}

        # Hydrate domain objects safely
        session_state = SessionState(session_id=session_id, messages=messages, metadata=meta_dict)
        self._hydrate_session_state(session_state)
        return Session(session_id=session_id, state=session_state)

    def _hydrate_session_state(self, state: SessionState) -> None:
        """
        Hydrates ExecutionIntent and StructuredPlan from metadata_dict.
        Re-establishes canonical execution_intent link if intent_ids match.
        Fails safely on corrupt or missing data.
        """
        meta = state.metadata
        intent_obj: Optional[ExecutionIntent] = None
        raw_intent = meta.get("execution_intent")
        if isinstance(raw_intent, dict):
            try:
                intent_obj = ExecutionIntent.from_dict(raw_intent)
                meta["execution_intent"] = intent_obj
            except Exception:
                meta.pop("execution_intent", None)
        elif isinstance(raw_intent, ExecutionIntent):
            intent_obj = raw_intent

        raw_plan = meta.get("active_plan")
        if isinstance(raw_plan, dict):
            try:
                plan_obj = StructuredPlan.from_dict(raw_plan)
                if intent_obj is not None and (plan_obj.intent_id == intent_obj.intent_id or not plan_obj.intent_id):
                    plan_obj.execution_intent = intent_obj
                    if not plan_obj.intent_id:
                        plan_obj.intent_id = intent_obj.intent_id
                meta["active_plan"] = plan_obj
            except Exception:
                meta.pop("active_plan", None)

    def list_ids(self) -> list[str]:
        db = sqlite3.connect(self.path)
        try:
            rows = db.execute("SELECT id FROM sessions ORDER BY id").fetchall()
        finally:
            db.close()
        return [row[0] for row in rows]

