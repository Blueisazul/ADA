import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from ada.core.models import (
    canonicalize_payload,
    CausalViolationError,
    ExecutionAttempt,
    TrajectoryEvent,
    TrajectoryEventType,
)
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
        self._lock = threading.RLock()
        db = self._connect()
        try:
            db.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, messages TEXT NOT NULL)")
            cols = [row[1] for row in db.execute("PRAGMA table_info(sessions)").fetchall()]
            if "metadata_json" not in cols:
                db.execute("ALTER TABLE sessions ADD COLUMN metadata_json TEXT")

            # 0.5-G.2 Durable Execution Trajectory Tables
            db.execute("""
                CREATE TABLE IF NOT EXISTS execution_attempts (
                    execution_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    intent_id TEXT NOT NULL,
                    plan_id TEXT NOT NULL,
                    plan_revision INTEGER NOT NULL DEFAULT 1,
                    step_id TEXT NOT NULL,
                    step_attempt INTEGER NOT NULL DEFAULT 1,
                    action_id TEXT NOT NULL,
                    approved_request_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    metadata_json TEXT,
                    FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE RESTRICT
                );
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_attempts_session ON execution_attempts(session_id);")
            db.execute("CREATE INDEX IF NOT EXISTS idx_attempts_step ON execution_attempts(plan_id, step_id);")

            db.execute("""
                CREATE TABLE IF NOT EXISTS execution_trajectory (
                    event_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    action_id TEXT,
                    execution_id TEXT,
                    sequence_number INTEGER NOT NULL,
                    causal_parent_id TEXT,
                    causal_root_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    FOREIGN KEY(execution_id) REFERENCES execution_attempts(execution_id) ON DELETE RESTRICT,
                    FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE RESTRICT,
                    UNIQUE(session_id, sequence_number),
                    UNIQUE(session_id, idempotency_key)
                );
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_trajectory_session_seq ON execution_trajectory(session_id, sequence_number ASC);")
            db.execute("CREATE INDEX IF NOT EXISTS idx_trajectory_execution ON execution_trajectory(execution_id);")
            db.execute("CREATE INDEX IF NOT EXISTS idx_trajectory_causal ON execution_trajectory(causal_root_id);")

            # Phase 2.1 Persistent Jobs & Sequenced Session Events
            db.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    started_at REAL,
                    finished_at REAL,
                    result_json TEXT,
                    error TEXT,
                    metadata_json TEXT
                );
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_session ON jobs(session_id, created_at DESC);")
            db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);")

            db.execute("""
                CREATE TABLE IF NOT EXISTS session_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    timestamp REAL NOT NULL
                );
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_session_events_sid_seq ON session_events(session_id, sequence ASC);")

            db.commit()
        finally:
            db.close()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5.0)
        db.execute("PRAGMA journal_mode=WAL;")
        db.execute("PRAGMA busy_timeout=5000;")
        return db

    def _prepare_metadata_for_storage(self, state: SessionState) -> Dict[str, Any]:
        raw_meta = dict(getattr(state, "metadata", {}) or {})
        meta = {k: v for k, v in raw_meta.items() if k not in FORBIDDEN_SCOPE_KEYS}

        intent_obj = getattr(state, "execution_intent", None) or meta.get("execution_intent")
        if isinstance(intent_obj, ExecutionIntent):
            meta["execution_intent"] = intent_obj.to_dict()
        elif isinstance(intent_obj, dict):
            try:
                meta["execution_intent"] = ExecutionIntent.from_dict(intent_obj).to_dict()
            except Exception:
                meta.pop("execution_intent", None)

        plan_obj = getattr(state, "active_plan", None) or meta.get("active_plan")
        if isinstance(plan_obj, StructuredPlan):
            plan_dict = plan_obj.to_dict()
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

        session_state = SessionState(session_id=session_id, messages=messages, metadata=meta_dict)
        self._hydrate_session_state(session_state)
        return Session(session_id=session_id, state=session_state)

    def _hydrate_session_state(self, state: SessionState) -> None:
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

    # ============================================================================
    # 0.5-G.2 Durable Execution Trajectory & Attempt Primitives
    # ============================================================================

    def save_execution_attempt(self, attempt: ExecutionAttempt) -> None:
        db = sqlite3.connect(self.path)
        try:
            meta_json = json.dumps(attempt.metadata) if attempt.metadata else None
            db.execute(
                """
                INSERT OR REPLACE INTO execution_attempts (
                    execution_id, session_id, intent_id, plan_id, plan_revision,
                    step_id, step_attempt, action_id, approved_request_id,
                    created_at, updated_at, status, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt.execution_id,
                    attempt.session_id,
                    attempt.intent_id,
                    attempt.plan_id,
                    attempt.plan_revision,
                    attempt.step_id,
                    attempt.step_attempt,
                    attempt.action_id,
                    attempt.approved_request_id,
                    attempt.created_at,
                    attempt.updated_at,
                    attempt.status,
                    meta_json,
                ),
            )
            db.commit()
        finally:
            db.close()

    def get_execution_attempt(self, execution_id: str) -> Optional[ExecutionAttempt]:
        db = sqlite3.connect(self.path)
        try:
            row = db.execute(
                """
                SELECT execution_id, session_id, intent_id, plan_id, plan_revision,
                       step_id, step_attempt, action_id, approved_request_id,
                       created_at, updated_at, status, metadata_json
                FROM execution_attempts WHERE execution_id = ?
                """,
                (execution_id,),
            ).fetchone()
        finally:
            db.close()

        if not row:
            return None

        meta_dict = {}
        if row[12]:
            try:
                meta_dict = json.loads(row[12])
            except Exception:
                meta_dict = {}

        return ExecutionAttempt(
            execution_id=row[0],
            session_id=row[1],
            intent_id=row[2],
            plan_id=row[3],
            plan_revision=row[4],
            step_id=row[5],
            step_attempt=row[6],
            action_id=row[7],
            approved_request_id=row[8],
            created_at=row[9],
            updated_at=row[10],
            status=row[11],
            metadata=meta_dict,
        )

    def list_execution_attempts(self, session_id: str) -> List[ExecutionAttempt]:
        db = sqlite3.connect(self.path)
        try:
            rows = db.execute(
                """
                SELECT execution_id, session_id, intent_id, plan_id, plan_revision,
                       step_id, step_attempt, action_id, approved_request_id,
                       created_at, updated_at, status, metadata_json
                FROM execution_attempts WHERE session_id = ? ORDER BY created_at ASC
                """,
                (session_id,),
            ).fetchall()
        finally:
            db.close()

        attempts = []
        for row in rows:
            meta_dict = {}
            if row[12]:
                try:
                    meta_dict = json.loads(row[12])
                except Exception:
                    meta_dict = {}
            attempts.append(
                ExecutionAttempt(
                    execution_id=row[0],
                    session_id=row[1],
                    intent_id=row[2],
                    plan_id=row[3],
                    plan_revision=row[4],
                    step_id=row[5],
                    step_attempt=row[6],
                    action_id=row[7],
                    approved_request_id=row[8],
                    created_at=row[9],
                    updated_at=row[10],
                    status=row[11],
                    metadata=meta_dict,
                )
            )
        return attempts

    def update_execution_attempt_status(self, execution_id: str, status: str, updated_at: Optional[str] = None) -> None:
        """
        Updates the cached status column of an ExecutionAttempt.
        NOTE: ExecutionAttempt.status is a DERIVED PROJECTION.
        The historical single source of truth remains execution_trajectory.
        """
        from datetime import datetime, timezone
        ts = updated_at or datetime.now(timezone.utc).isoformat()
        db = sqlite3.connect(self.path)
        try:
            db.execute(
                "UPDATE execution_attempts SET status = ?, updated_at = ? WHERE execution_id = ?",
                (status, ts, execution_id),
            )
            db.commit()
        finally:
            db.close()

    def append_trajectory_event(self, event: TrajectoryEvent) -> TrajectoryEvent:
        """
        Atomically appends a TrajectoryEvent to execution_trajectory.

        Guarantees:
        - Atomic transaction using BEGIN IMMEDIATE.
        - Monotonic sequence allocation per session: (SELECT COALESCE(MAX(sequence_number), 0) + 1).
        - Idempotency per session_id + idempotency_key:
          * Same key + same semantic payload -> returns existing persisted event.
          * Same key + conflicting semantic payload -> raises CausalViolationError.
        """
        db = sqlite3.connect(self.path, timeout=30.0)
        try:
            db.execute("BEGIN IMMEDIATE")

            # Check if idempotency key already exists for this session
            existing_row = db.execute(
                """
                SELECT event_id, session_id, action_id, execution_id, sequence_number,
                       causal_parent_id, causal_root_id, event_type, payload_json,
                       idempotency_key, timestamp
                FROM execution_trajectory
                WHERE session_id = ? AND idempotency_key = ?
                """,
                (event.session_id, event.idempotency_key),
            ).fetchone()

            if existing_row:
                # Deserialize existing payload
                try:
                    existing_payload = json.loads(existing_row[8])
                except Exception:
                    existing_payload = {}

                # Check semantic identity match
                existing_type = existing_row[7]
                existing_action = existing_row[2]
                existing_exec = existing_row[3]

                type_matches = (existing_type == (event.event_type.value if isinstance(event.event_type, TrajectoryEventType) else str(event.event_type)))
                action_matches = (existing_action == event.action_id)
                exec_matches = (existing_exec == event.execution_id)
                payload_matches = (canonicalize_payload(existing_payload) == canonicalize_payload(event.payload))

                if type_matches and action_matches and exec_matches and payload_matches:
                    db.commit()
                    return TrajectoryEvent(
                        event_id=existing_row[0],
                        session_id=existing_row[1],
                        action_id=existing_row[2],
                        execution_id=existing_row[3],
                        sequence_number=existing_row[4],
                        causal_parent_id=existing_row[5],
                        causal_root_id=existing_row[6],
                        event_type=TrajectoryEventType(existing_row[7]),
                        payload=existing_payload,
                        idempotency_key=existing_row[9],
                        timestamp=existing_row[10],
                    )
                else:
                    db.rollback()
                    raise CausalViolationError(
                        f"Idempotency conflict for session '{event.session_id}' and key '{event.idempotency_key}': "
                        "submitted event payload or metadata differs from persisted event."
                    )

            # Sequence allocation per session
            seq_row = db.execute(
                "SELECT COALESCE(MAX(sequence_number), 0) + 1 FROM execution_trajectory WHERE session_id = ?",
                (event.session_id,),
            ).fetchone()
            allocated_seq = seq_row[0] if seq_row else 1

            event_type_str = event.event_type.value if isinstance(event.event_type, TrajectoryEventType) else str(event.event_type)
            payload_json = canonicalize_payload(event.payload).decode('utf-8')

            db.execute(
                """
                INSERT INTO execution_trajectory (
                    event_id, session_id, action_id, execution_id, sequence_number,
                    causal_parent_id, causal_root_id, event_type, payload_json,
                    idempotency_key, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    event.session_id,
                    event.action_id,
                    event.execution_id,
                    allocated_seq,
                    event.causal_parent_id,
                    event.causal_root_id,
                    event_type_str,
                    payload_json,
                    event.idempotency_key,
                    event.timestamp,
                ),
            )
            db.commit()

            # Return event with allocated sequence_number
            return TrajectoryEvent(
                event_id=event.event_id,
                session_id=event.session_id,
                action_id=event.action_id,
                execution_id=event.execution_id,
                sequence_number=allocated_seq,
                causal_parent_id=event.causal_parent_id,
                causal_root_id=event.causal_root_id,
                event_type=event.event_type,
                payload=dict(event.payload),
                idempotency_key=event.idempotency_key,
                timestamp=event.timestamp,
            )
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def get_trajectory(self, session_id: str) -> List[TrajectoryEvent]:
        """
        Retrieves all trajectory events for session_id ordered strictly by sequence_number ASC.
        """
        db = sqlite3.connect(self.path)
        try:
            rows = db.execute(
                """
                SELECT event_id, session_id, action_id, execution_id, sequence_number,
                       causal_parent_id, causal_root_id, event_type, payload_json,
                       idempotency_key, timestamp
                FROM execution_trajectory
                WHERE session_id = ?
                ORDER BY sequence_number ASC
                """,
                (session_id,),
            ).fetchall()
        finally:
            db.close()

        events = []
        for row in rows:
            try:
                payload = json.loads(row[8]) if row[8] else {}
            except Exception:
                payload = {}

            events.append(
                TrajectoryEvent(
                    event_id=row[0],
                    session_id=row[1],
                    action_id=row[2],
                    execution_id=row[3],
                    sequence_number=row[4],
                    causal_parent_id=row[5],
                    causal_root_id=row[6],
                    event_type=TrajectoryEventType(row[7]),
                    payload=payload,
                    idempotency_key=row[9],
                    timestamp=row[10],
                )
            )
        return events

    def get_trajectory_event(self, event_id: str) -> Optional[TrajectoryEvent]:
        db = sqlite3.connect(self.path)
        try:
            row = db.execute(
                """
                SELECT event_id, session_id, action_id, execution_id, sequence_number,
                       causal_parent_id, causal_root_id, event_type, payload_json,
                       idempotency_key, timestamp
                FROM execution_trajectory
                WHERE event_id = ?
                """,
                (event_id,),
            ).fetchone()
        finally:
            db.close()

        if not row:
            return None

        try:
            payload = json.loads(row[8]) if row[8] else {}
        except Exception:
            payload = {}

        return TrajectoryEvent(
            event_id=row[0],
            session_id=row[1],
            action_id=row[2],
            execution_id=row[3],
            sequence_number=row[4],
            causal_parent_id=row[5],
            causal_root_id=row[6],
            event_type=TrajectoryEventType(row[7]),
            payload=payload,
            idempotency_key=row[9],
            timestamp=row[10],
        )

    def archive_session(self, session_id: str) -> None:
        """
        Sets operational state of session to ARCHIVED in session metadata.
        Preserves all execution_trajectory rows intact.
        """
        session = self.load(session_id)
        if session and session.state:
            session.state.metadata["status"] = "ARCHIVED"
            self.save(session)

    # ------------------------------------------------------------------
    # Phase 2.1 — Persistent Session Event Log & Async Jobs
    # ------------------------------------------------------------------

    def list_sessions(self) -> List[Dict[str, Any]]:
        """Lists all persisted session ids and basic metadata."""
        with self._lock:
            db = self._connect()
            try:
                rows = db.execute("SELECT id, messages, metadata_json FROM sessions ORDER BY rowid DESC").fetchall()
            finally:
                db.close()
        result: List[Dict[str, Any]] = []
        for sid, raw_msgs, raw_meta in rows:
            try:
                msgs = json.loads(raw_msgs) if raw_msgs else []
            except Exception:
                msgs = []
            try:
                meta = json.loads(raw_meta) if raw_meta else {}
            except Exception:
                meta = {}
            result.append({
                "session_id": sid,
                "message_count": len(msgs),
                "active_mode": meta.get("active_mode", "CODE"),
                "workspace_path": meta.get("workspace_path", ""),
                "status": meta.get("status", "ACTIVE"),
            })
        return result

    def append_session_event(
        self,
        *,
        event_id: str,
        session_id: str,
        event_type: str,
        payload: Dict[str, Any],
        timestamp: float,
    ) -> int:
        """Appends a session event and returns its monotonic sequence number."""
        payload_json = json.dumps(payload or {}, default=str, ensure_ascii=False)
        with self._lock:
            db = self._connect()
            try:
                cur = db.execute(
                    """
                    INSERT INTO session_events (event_id, session_id, event_type, payload_json, timestamp)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (event_id, session_id or "", event_type, payload_json, float(timestamp)),
                )
                db.commit()
                return int(cur.lastrowid)
            finally:
                db.close()

    def list_session_events(
        self,
        session_id: str,
        after_sequence: int = 0,
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        """Retrieves persisted session events strictly after `after_sequence` in ascending order."""
        with self._lock:
            db = self._connect()
            try:
                rows = db.execute(
                    """
                    SELECT sequence, event_id, session_id, event_type, payload_json, timestamp
                    FROM session_events
                    WHERE session_id = ? AND sequence > ?
                    ORDER BY sequence ASC
                    LIMIT ?
                    """,
                    (session_id, int(after_sequence), int(limit)),
                ).fetchall()
            finally:
                db.close()
        events: List[Dict[str, Any]] = []
        for seq, eid, sid, etype, pjson, ts in rows:
            try:
                payload = json.loads(pjson) if pjson else {}
            except Exception:
                payload = {}
            events.append({
                "sequence": int(seq),
                "event_id": eid,
                "session_id": sid,
                "type": etype,
                "payload": payload,
                "timestamp": float(ts),
            })
        return events

    def save_job(self, record: Dict[str, Any]) -> None:
        """Inserts or updates a persistent JobRecord dictionary."""
        result_json = json.dumps(record["result"], default=str, ensure_ascii=False) if record.get("result") is not None else None
        meta_json = json.dumps(record.get("metadata") or {}, default=str, ensure_ascii=False)
        with self._lock:
            db = self._connect()
            try:
                db.execute(
                    """
                    INSERT OR REPLACE INTO jobs (
                        job_id, session_id, prompt, status, created_at,
                        started_at, finished_at, result_json, error, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record["job_id"],
                        record["session_id"],
                        record["prompt"],
                        record["status"],
                        float(record["created_at"]),
                        record.get("started_at"),
                        record.get("finished_at"),
                        result_json,
                        record.get("error"),
                        meta_json,
                    ),
                )
                db.commit()
            finally:
                db.close()

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Loads a single JobRecord dictionary by job_id."""
        with self._lock:
            db = self._connect()
            try:
                row = db.execute(
                    """
                    SELECT job_id, session_id, prompt, status, created_at,
                           started_at, finished_at, result_json, error, metadata_json
                    FROM jobs WHERE job_id = ?
                    """,
                    (job_id,),
                ).fetchone()
            finally:
                db.close()
        if not row:
            return None
        return self._row_to_job_dict(row)

    def list_jobs(
        self,
        session_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """Lists persisted jobs filtered optionally by session_id and/or status."""
        clauses: List[str] = []
        params: List[Any] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(int(limit))
        with self._lock:
            db = self._connect()
            try:
                rows = db.execute(
                    f"""
                    SELECT job_id, session_id, prompt, status, created_at,
                           started_at, finished_at, result_json, error, metadata_json
                    FROM jobs
                    {where_sql}
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    tuple(params),
                ).fetchall()
            finally:
                db.close()
        return [self._row_to_job_dict(r) for r in rows]

    def mark_interrupted_jobs_failed(
        self,
        reason: str = "PROCESS_INTERRUPTED_AT_SHUTDOWN",
    ) -> List[Dict[str, Any]]:
        """Marks any QUEUED or RUNNING jobs left over from a prior process as FAILED."""
        now = time.time()
        with self._lock:
            db = self._connect()
            try:
                rows = db.execute(
                    """
                    SELECT job_id, session_id, prompt, status, created_at,
                           started_at, finished_at, result_json, error, metadata_json
                    FROM jobs
                    WHERE status IN ('queued', 'running')
                    """,
                ).fetchall()
                affected = [self._row_to_job_dict(r) for r in rows]
                if affected:
                    db.execute(
                        """
                        UPDATE jobs
                        SET status = 'failed', finished_at = ?, error = ?
                        WHERE status IN ('queued', 'running')
                        """,
                        (now, reason),
                    )
                    db.commit()
                    for item in affected:
                        item["status"] = "failed"
                        item["finished_at"] = now
                        item["error"] = reason
            finally:
                db.close()
        return affected

    @staticmethod
    def _row_to_job_dict(row: Any) -> Dict[str, Any]:
        try:
            result = json.loads(row[7]) if row[7] else None
        except Exception:
            result = None
        try:
            metadata = json.loads(row[9]) if row[9] else {}
        except Exception:
            metadata = {}
        return {
            "job_id": row[0],
            "session_id": row[1],
            "prompt": row[2],
            "status": row[3],
            "created_at": float(row[4]),
            "started_at": float(row[5]) if row[5] is not None else None,
            "finished_at": float(row[6]) if row[6] is not None else None,
            "result": result,
            "error": row[8],
            "metadata": metadata,
        }
