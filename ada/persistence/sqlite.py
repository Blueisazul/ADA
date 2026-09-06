"""
SQLite Local Persistence Implementation for ADA (Phase 12.8)
Provides transactional, thread-safe, atomic SQLite storage for Projects, Tasks, Plans,
ServiceRequests, ServiceResponses, and ServiceEvents.
"""

import os
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Any, Tuple

from ada.project import Project, ProjectComponent, ProjectStatus
from ada.task import Task, TaskStatus
from ada.planner import Plan, PlanStatus
from ada.service.contract import ServiceRequest, ServiceResponse, ServiceStatus
from ada.service.events import ServiceEvent, ServiceEventType
from ada.persistence.base import (
    PersistenceStore, PersistenceError, IncompatibleSchemaError, PersistenceCorruptionError, SCHEMA_VERSION
)

SECRET_KEYS = {"api_key", "password", "secret", "token", "authorization", "bearer", "private_key"}


def sanitize_dict(d: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Redacts known secret keys from metadata/payload dictionaries before persistence."""
    if not d or not isinstance(d, dict):
        return {}
    sanitized = {}
    for k, v in d.items():
        if k.lower() in SECRET_KEYS or "secret" in k.lower() or "token" in k.lower():
            sanitized[k] = "[REDACTED]"
        elif isinstance(v, dict):
            sanitized[k] = sanitize_dict(v)
        elif isinstance(v, list):
            sanitized[k] = [sanitize_dict(item) if isinstance(item, dict) else item for item in v]
        else:
            sanitized[k] = v
    return sanitized


class SQLitePersistenceStore(PersistenceStore):
    """
    SQLite-backed durable storage implementation.
    Uses WAL journal mode, transactions, user_version schema control, and RLock concurrency.
    """

    def __init__(self, db_path: str) -> None:
        self.db_path = str(db_path)
        db_dir = os.path.dirname(self.db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)

        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        if self._conn is None:
            try:
                conn = sqlite3.connect(self.db_path, check_same_thread=False)
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA busy_timeout=5000;")
                conn.execute("PRAGMA foreign_keys=ON;")
                self._conn = conn
            except sqlite3.DatabaseError as ex:
                raise PersistenceCorruptionError(f"Failed to open database '{self.db_path}': {ex}")
        return self._conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("PRAGMA user_version;")
                current_ver = cursor.fetchone()[0]

                if current_ver > SCHEMA_VERSION:
                    raise IncompatibleSchemaError(
                        f"Database schema version {current_ver} is newer than supported version {SCHEMA_VERSION}"
                    )

                if current_ver == 0:
                    cursor.executescript("""
                    CREATE TABLE IF NOT EXISTS projects (
                        project_id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        workspace TEXT NOT NULL,
                        description TEXT,
                        status TEXT NOT NULL,
                        created_at TEXT,
                        metadata_json TEXT
                    );

                    CREATE TABLE IF NOT EXISTS components (
                        component_id TEXT NOT NULL,
                        project_id TEXT NOT NULL,
                        name TEXT NOT NULL,
                        component_type TEXT NOT NULL,
                        path TEXT NOT NULL,
                        description TEXT,
                        metadata_json TEXT,
                        PRIMARY KEY (project_id, component_id)
                    );

                    CREATE TABLE IF NOT EXISTS tasks (
                        task_id TEXT PRIMARY KEY,
                        project_id TEXT NOT NULL,
                        title TEXT NOT NULL,
                        description TEXT,
                        status TEXT NOT NULL,
                        priority INTEGER NOT NULL,
                        dependencies_json TEXT,
                        component_id TEXT,
                        created_at TEXT,
                        updated_at TEXT,
                        metadata_json TEXT
                    );

                    CREATE TABLE IF NOT EXISTS plans (
                        plan_id TEXT PRIMARY KEY,
                        project_id TEXT NOT NULL,
                        objective TEXT NOT NULL,
                        status TEXT NOT NULL,
                        task_ids_json TEXT,
                        created_at TEXT,
                        updated_at TEXT,
                        metadata_json TEXT
                    );

                    CREATE TABLE IF NOT EXISTS service_requests (
                        request_id TEXT PRIMARY KEY,
                        owner_principal_id TEXT,
                        project_id TEXT,
                        objective TEXT NOT NULL,
                        workspace TEXT NOT NULL,
                        status TEXT NOT NULL,
                        cancellation_requested INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT,
                        updated_at TEXT,
                        metadata_json TEXT
                    );

                    CREATE TABLE IF NOT EXISTS service_responses (
                        request_id TEXT PRIMARY KEY,
                        project_id TEXT,
                        status TEXT NOT NULL,
                        success INTEGER NOT NULL,
                        summary TEXT,
                        error TEXT,
                        result_json TEXT,
                        finished_at TEXT,
                        duration_ms INTEGER
                    );

                    CREATE TABLE IF NOT EXISTS service_events (
                        request_id TEXT NOT NULL,
                        sequence INTEGER NOT NULL,
                        event_type TEXT NOT NULL,
                        timestamp TEXT NOT NULL,
                        project_id TEXT,
                        task_id TEXT,
                        payload_json TEXT,
                        PRIMARY KEY (request_id, sequence)
                    );
                    """)
                    cursor.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")
                    conn.commit()

            except sqlite3.DatabaseError as ex:
                raise PersistenceCorruptionError(f"Database initialization error: {ex}")

    def save_project(self, project: Project) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                data = project.to_dict()
                meta = sanitize_dict(data.get("metadata", {}))

                cursor = conn.cursor()
                cursor.execute("""
                INSERT OR REPLACE INTO projects (project_id, name, workspace, description, status, created_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?);
                """, (
                    data["project_id"],
                    data["name"],
                    data["workspace"],
                    data.get("description", ""),
                    data["status"],
                    data.get("created_at"),
                    json.dumps(meta)
                ))

                # Components
                for comp in project.components:
                    c_dict = comp.to_dict()
                    cursor.execute("""
                    INSERT OR REPLACE INTO components (component_id, project_id, name, component_type, path, description, metadata_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?);
                    """, (
                        c_dict["component_id"],
                        project.project_id,
                        c_dict["name"],
                        c_dict.get("component_type", "src"),
                        c_dict["path"],
                        c_dict.get("description", ""),
                        json.dumps(sanitize_dict(c_dict.get("metadata", {})))
                    ))

                # Tasks
                for task in project.tasks:
                    self.save_task(task)

                conn.commit()
            except sqlite3.DatabaseError as ex:
                conn.rollback()
                raise PersistenceError(f"Failed to save project '{project.project_id}': {ex}")

    def load_project(self, project_id: str) -> Optional[Project]:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT project_id, name, workspace, description, status, created_at, metadata_json FROM projects WHERE project_id = ?;", (project_id,))
                row = cursor.fetchone()
                if not row:
                    return None

                p_id, name, ws, desc, status_str, created_at, meta_json = row
                meta = json.loads(meta_json) if meta_json else {}

                # Load components
                cursor.execute("SELECT component_id, name, component_type, path, description, metadata_json FROM components WHERE project_id = ?;", (project_id,))
                comp_rows = cursor.fetchall()
                comps = []
                for c_id, c_name, c_ctype, c_path, c_desc, c_meta in comp_rows:
                    comps.append({
                        "component_id": c_id,
                        "name": c_name,
                        "component_type": c_ctype,
                        "path": c_path,
                        "description": c_desc,
                        "metadata": json.loads(c_meta) if c_meta else {}
                    })

                # Load tasks
                cursor.execute("SELECT task_id, project_id, title, description, status, priority, dependencies_json, component_id, created_at, updated_at, metadata_json FROM tasks WHERE project_id = ?;", (project_id,))
                task_rows = cursor.fetchall()
                tasks = []
                for t_row in task_rows:
                    t_id, t_pid, t_title, t_desc, t_stat, t_prio, t_deps_j, t_cid, t_cat, t_uat, t_meta_j = t_row
                    tasks.append({
                        "task_id": t_id,
                        "project_id": t_pid,
                        "title": t_title,
                        "description": t_desc,
                        "status": t_stat,
                        "priority": t_prio,
                        "dependencies": json.loads(t_deps_j) if t_deps_j else [],
                        "component_id": t_cid,
                        "created_at": t_cat,
                        "updated_at": t_uat,
                        "metadata": json.loads(t_meta_j) if t_meta_j else {}
                    })

                p_dict = {
                    "project_id": p_id,
                    "name": name,
                    "workspace": ws,
                    "description": desc,
                    "status": status_str,
                    "components": comps,
                    "tasks": tasks,
                    "created_at": created_at,
                    "metadata": meta
                }
                return Project.from_dict(p_dict)
            except (sqlite3.DatabaseError, Exception) as ex:
                raise PersistenceCorruptionError(f"Failed to load project '{project_id}': {ex}")

    def list_projects(self) -> List[str]:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT project_id FROM projects ORDER BY created_at DESC;")
                return [r[0] for r in cursor.fetchall()]
            except sqlite3.DatabaseError as ex:
                raise PersistenceError(f"Failed to list projects: {ex}")

    def save_task(self, task: Task) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                t_dict = task.to_dict()
                cursor = conn.cursor()
                cursor.execute("""
                INSERT OR REPLACE INTO tasks (task_id, project_id, title, description, status, priority, dependencies_json, component_id, created_at, updated_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """, (
                    t_dict["task_id"],
                    t_dict["project_id"],
                    t_dict["title"],
                    t_dict.get("description", ""),
                    t_dict["status"],
                    t_dict.get("priority", 0),
                    json.dumps(t_dict.get("dependencies", [])),
                    t_dict.get("component_id"),
                    t_dict.get("created_at"),
                    t_dict.get("updated_at"),
                    json.dumps(sanitize_dict(t_dict.get("metadata", {})))
                ))
                conn.commit()
            except sqlite3.DatabaseError as ex:
                conn.rollback()
                raise PersistenceError(f"Failed to save task '{task.task_id}': {ex}")

    def load_task(self, task_id: str) -> Optional[Task]:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT task_id, project_id, title, description, status, priority, dependencies_json, component_id, created_at, updated_at, metadata_json FROM tasks WHERE task_id = ?;", (task_id,))
                r = cursor.fetchone()
                if not r:
                    return None
                t_id, t_pid, t_title, t_desc, t_stat, t_prio, t_deps_j, t_cid, t_cat, t_uat, t_meta_j = r
                t_dict = {
                    "task_id": t_id,
                    "project_id": t_pid,
                    "title": t_title,
                    "description": t_desc,
                    "status": t_stat,
                    "priority": t_prio,
                    "dependencies": json.loads(t_deps_j) if t_deps_j else [],
                    "component_id": t_cid,
                    "created_at": t_cat,
                    "updated_at": t_uat,
                    "metadata": json.loads(t_meta_j) if t_meta_j else {}
                }
                return Task.from_dict(t_dict)
            except (sqlite3.DatabaseError, Exception) as ex:
                raise PersistenceCorruptionError(f"Failed to load task '{task_id}': {ex}")

    def save_plan(self, plan: Plan) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                p_dict = plan.to_dict()
                cursor = conn.cursor()
                cursor.execute("""
                INSERT OR REPLACE INTO plans (plan_id, project_id, objective, status, task_ids_json, created_at, updated_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """, (
                    p_dict["plan_id"],
                    p_dict["project_id"],
                    p_dict["objective"],
                    p_dict["status"],
                    json.dumps(p_dict.get("task_ids", [])),
                    p_dict.get("created_at"),
                    p_dict.get("updated_at"),
                    json.dumps(sanitize_dict(p_dict.get("metadata", {})))
                ))
                conn.commit()
            except sqlite3.DatabaseError as ex:
                conn.rollback()
                raise PersistenceError(f"Failed to save plan '{plan.plan_id}': {ex}")

    def load_plan(self, plan_id: str) -> Optional[Plan]:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT plan_id, project_id, objective, status, task_ids_json, created_at, updated_at, metadata_json FROM plans WHERE plan_id = ?;", (plan_id,))
                r = cursor.fetchone()
                if not r:
                    return None
                p_id, p_pid, p_obj, p_stat, p_tids_j, p_cat, p_uat, p_meta_j = r
                p_dict = {
                    "plan_id": p_id,
                    "project_id": p_pid,
                    "objective": p_obj,
                    "status": p_stat,
                    "task_ids": json.loads(p_tids_j) if p_tids_j else [],
                    "created_at": p_cat,
                    "updated_at": p_uat,
                    "metadata": json.loads(p_meta_j) if p_meta_j else {}
                }
                return Plan.from_dict(p_dict)
            except (sqlite3.DatabaseError, Exception) as ex:
                raise PersistenceCorruptionError(f"Failed to load plan '{plan_id}': {ex}")

    def save_request(self, request: ServiceRequest, owner_principal_id: Optional[str] = None) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                meta = sanitize_dict(request.metadata)
                owner_id = owner_principal_id or getattr(request, "owner_principal_id", None)
                cursor = conn.cursor()
                now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                cursor.execute("""
                INSERT OR REPLACE INTO service_requests (request_id, owner_principal_id, project_id, objective, workspace, status, cancellation_requested, created_at, updated_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """, (
                    request.request_id,
                    owner_id,
                    request.project_id,
                    request.objective,
                    request.workspace,
                    "ACCEPTED",
                    0,
                    now,
                    now,
                    json.dumps(meta)
                ))
                conn.commit()
            except sqlite3.DatabaseError as ex:
                conn.rollback()
                raise PersistenceError(f"Failed to save request '{request.request_id}': {ex}")

    def load_request(self, request_id: str) -> Optional[ServiceRequest]:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT request_id, owner_principal_id, project_id, objective, workspace, status, cancellation_requested, created_at, updated_at, metadata_json FROM service_requests WHERE request_id = ?;", (request_id,))
                r = cursor.fetchone()
                if not r:
                    return None
                req_id, owner_id, pid, obj, ws, status_str, canc_req, cat, uat, meta_j = r
                meta = json.loads(meta_j) if meta_j else {}
                return ServiceRequest.create(
                    objective=obj,
                    workspace=ws,
                    request_id=req_id,
                    project_id=pid,
                    metadata=meta,
                    owner_principal_id=owner_id
                )
            except (sqlite3.DatabaseError, Exception) as ex:
                raise PersistenceCorruptionError(f"Failed to load request '{request_id}': {ex}")

    def update_request_status(self, request_id: str, status: ServiceStatus, cancellation_requested: bool = False) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                cursor.execute("""
                UPDATE service_requests
                SET status = ?, cancellation_requested = ?, updated_at = ?
                WHERE request_id = ?;
                """, (status.value, 1 if cancellation_requested else 0, now, request_id))
                conn.commit()
            except sqlite3.DatabaseError as ex:
                conn.rollback()
                raise PersistenceError(f"Failed to update request status for '{request_id}': {ex}")

    def save_response(self, response: ServiceResponse) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                data = response.to_dict()
                meta = sanitize_dict(response.metadata)
                res_dict = dict(data)
                res_dict["metadata"] = meta

                cursor.execute("""
                INSERT OR REPLACE INTO service_responses (request_id, project_id, status, success, summary, error, result_json, finished_at, duration_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """, (
                    response.request_id,
                    response.project_id,
                    response.status.value,
                    1 if response.success else 0,
                    response.summary,
                    response.errors[0].get("message") if response.errors else None,
                    json.dumps(res_dict),
                    response.finished_at,
                    response.duration_ms
                ))
                conn.commit()
            except sqlite3.DatabaseError as ex:
                conn.rollback()
                raise PersistenceError(f"Failed to save response for '{response.request_id}': {ex}")

    def load_response(self, request_id: str) -> Optional[ServiceResponse]:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT result_json FROM service_responses WHERE request_id = ?;", (request_id,))
                r = cursor.fetchone()
                if not r or not r[0]:
                    return None
                data = json.loads(r[0])
                status = ServiceStatus.from_str(data["status"])
                return ServiceResponse(
                    request_id=data["request_id"],
                    project_id=data["project_id"],
                    status=status,
                    success=data["success"],
                    objective=data.get("objective", ""),
                    summary=data.get("summary", ""),
                    plan_id=data.get("plan_id"),
                    task_results=data.get("task_results", {}),
                    verification_results=data.get("verification_results", {}),
                    errors=data.get("errors", []),
                    metadata=data.get("metadata", {}),
                    started_at=data.get("started_at", ""),
                    finished_at=data.get("finished_at", ""),
                    duration_ms=data.get("duration_ms", 0)
                )
            except (sqlite3.DatabaseError, Exception) as ex:
                raise PersistenceCorruptionError(f"Failed to load response for '{request_id}': {ex}")

    def save_event(self, event: ServiceEvent) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                payload = sanitize_dict(event.payload)
                cursor = conn.cursor()
                cursor.execute("""
                INSERT OR REPLACE INTO service_events (request_id, sequence, event_type, timestamp, project_id, task_id, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?);
                """, (
                    event.request_id,
                    event.sequence,
                    event.event_type.value,
                    event.timestamp,
                    event.project_id,
                    event.task_id,
                    json.dumps(payload)
                ))
                conn.commit()
            except sqlite3.DatabaseError as ex:
                conn.rollback()
                raise PersistenceError(f"Failed to save event for '{event.request_id}': {ex}")

    def load_events(self, request_id: str, after_sequence: Optional[int] = None) -> List[ServiceEvent]:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                if after_sequence is not None:
                    cursor.execute("""
                    SELECT request_id, sequence, event_type, timestamp, project_id, task_id, payload_json
                    FROM service_events
                    WHERE request_id = ? AND sequence > ?
                    ORDER BY sequence ASC;
                    """, (request_id, after_sequence))
                else:
                    cursor.execute("""
                    SELECT request_id, sequence, event_type, timestamp, project_id, task_id, payload_json
                    FROM service_events
                    WHERE request_id = ?
                    ORDER BY sequence ASC;
                    """, (request_id,))

                rows = cursor.fetchall()
                events = []
                for r in rows:
                    req_id, seq, etype_str, ts, pid, tid, p_json = r
                    etype = ServiceEventType(etype_str) if etype_str in ServiceEventType._value2member_map_ else ServiceEventType.REQUEST_ACCEPTED
                    payload = json.loads(p_json) if p_json else {}
                    events.append(ServiceEvent(
                        event_id=f"{req_id}-{seq}",
                        request_id=req_id,
                        sequence=seq,
                        event_type=etype,
                        timestamp=ts,
                        project_id=pid,
                        task_id=tid,
                        payload=payload
                    ))
                return events
            except (sqlite3.DatabaseError, Exception) as ex:
                raise PersistenceCorruptionError(f"Failed to load events for '{request_id}': {ex}")

    def recover_interrupted_requests(self) -> int:
        """
        Paso 6: On restart, recovers requests left in non-terminal states (RUNNING, PLANNING, ACCEPTED, VERIFYING).
        Safely marks them as CANCELLED with 'recovered_after_restart': True in metadata, avoiding false success/completion.
        """
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("""
                SELECT request_id, project_id, objective, workspace, metadata_json
                FROM service_requests
                WHERE status IN ('ACCEPTED', 'PLANNING', 'RUNNING', 'VERIFYING');
                """)
                rows = cursor.fetchall()
                count = 0
                now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                for r_id, p_id, obj, ws, meta_j in rows:
                    meta = json.loads(meta_j) if meta_j else {}
                    meta["recovered_after_restart"] = True
                    meta["cancellation_requested"] = True

                    cursor.execute("""
                    UPDATE service_requests
                    SET status = 'CANCELLED', cancellation_requested = 1, updated_at = ?, metadata_json = ?
                    WHERE request_id = ?;
                    """, (now, json.dumps(meta), r_id))

                    # Also ensure a response record exists
                    resp = ServiceResponse(
                        request_id=r_id,
                        project_id=p_id or "unknown",
                        status=ServiceStatus.CANCELLED,
                        success=False,
                        objective=obj,
                        summary="Request execution was interrupted by ADA runtime restart.",
                        errors=[{"code": "INTERRUPTED_BY_RESTART", "message": "Execution interrupted by runtime restart"}],
                        metadata=meta,
                        started_at=now,
                        finished_at=now,
                        duration_ms=0
                    )
                    self.save_response(resp)
                    count += 1

                conn.commit()
                return count
            except sqlite3.DatabaseError as ex:
                conn.rollback()
                raise PersistenceError(f"Failed to recover interrupted requests: {ex}")

    def close(self) -> None:
        with self._lock:
            if self._conn:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None
