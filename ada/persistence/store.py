"""
ADA vNext — SQLite Persistence Store
Provides durable, thread-safe, transactional SQLite storage with WAL mode,
schema versioning, secret redaction, and restart recovery for non-terminal requests.
"""

import json

import os
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Union

from ada.core.models import (
    Project, ProjectComponent, ProjectStatus, Task, TaskStatus, TaskPriority,
    Plan, PlanStatus, ServiceRequest, ServiceResponse, ServiceStatus, ServiceEvent, ServiceEventType
)
from ada.security.policy import SecretRedactor

SCHEMA_VERSION = 1

class PersistenceError(Exception):
    pass

class IncompatibleSchemaError(PersistenceError):
    pass

class PersistenceCorruptionError(PersistenceError):
    pass

class SQLitePersistenceStore:
    def __init__(self, db_path: str = ".ada/ada.db") -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("PRAGMA user_version;")
                ver = cursor.fetchone()[0]

                if ver > SCHEMA_VERSION:
                    raise IncompatibleSchemaError(f"Database schema version {ver} is newer than supported {SCHEMA_VERSION}")

                if ver == 0:
                    cursor.executescript(f"""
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
                        priority TEXT NOT NULL,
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
                        created_at TEXT,
                        metadata_json TEXT,
                        options_json TEXT
                    );

                    CREATE TABLE IF NOT EXISTS service_responses (
                        request_id TEXT PRIMARY KEY,
                        project_id TEXT,
                        status TEXT NOT NULL,
                        success INTEGER NOT NULL,
                        summary TEXT,
                        plan_id TEXT,
                        task_results_json TEXT,
                        verification_results_json TEXT,
                        errors_json TEXT,
                        started_at TEXT,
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

                    PRAGMA user_version = {SCHEMA_VERSION};
                    """)
                    conn.commit()
            except sqlite3.DatabaseError as ex:
                raise PersistenceCorruptionError(f"DB init failed: {ex}")
            finally:
                conn.close()

    def close(self) -> None:
        pass

    def save_project(self, project: Project) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                meta = SecretRedactor.sanitize_dict(project.metadata)
                cursor.execute("""
                INSERT OR REPLACE INTO projects (project_id, name, workspace, description, status, created_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?);
                """, (
                    project.project_id, project.name, str(project.workspace), project.description,
                    project.status.value, project.created_at, json.dumps(meta)
                ))

                for comp in project.components:
                    c_meta = SecretRedactor.sanitize_dict(comp.metadata)
                    c_type = comp.component_type.value if hasattr(comp.component_type, "value") else str(comp.component_type)
                    cursor.execute("""
                    INSERT OR REPLACE INTO components (component_id, project_id, name, component_type, path, description, metadata_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?);
                    """, (
                        comp.component_id, comp.project_id, comp.name, c_type,
                        str(comp.path), comp.description, json.dumps(c_meta)
                    ))

                for task in project.tasks:
                    t_meta = SecretRedactor.sanitize_dict(task.metadata)
                    cursor.execute("""
                    INSERT OR REPLACE INTO tasks (task_id, project_id, title, description, status, priority, dependencies_json, component_id, created_at, updated_at, metadata_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """, (
                        task.task_id, task.project_id, task.title, task.description,
                        task.status.value, task.priority.value, json.dumps(task.dependencies),
                        task.component_id, task.created_at, task.updated_at, json.dumps(t_meta)
                    ))

                conn.commit()
            except sqlite3.DatabaseError as ex:
                raise PersistenceError(f"Failed to save project '{project.project_id}': {ex}")
            finally:
                conn.close()

    def load_project(self, project_id: str) -> Optional[Project]:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT name, workspace, description, status, created_at, metadata_json FROM projects WHERE project_id = ?;", (project_id,))
                row = cursor.fetchone()
                if not row:
                    return None

                name, ws, desc, st, cat, meta_json = row
                meta = json.loads(meta_json) if meta_json else {}

                project = Project(name=name, workspace=ws, project_id=project_id, description=desc or "", status=ProjectStatus(st), created_at=cat, metadata=meta)

                cursor.execute("SELECT component_id, name, component_type, path, description, metadata_json FROM components WHERE project_id = ?;", (project_id,))
                for cr in cursor.fetchall():
                    c_id, c_name, c_type, c_path, c_desc, c_meta_j = cr
                    project.add_component(c_name, c_type, c_path, description=c_desc or "")

                cursor.execute("SELECT task_id, title, description, status, priority, dependencies_json, component_id, created_at, updated_at, metadata_json FROM tasks WHERE project_id = ?;", (project_id,))
                for tr in cursor.fetchall():
                    t_id, title, t_desc, t_st, t_pri, deps_j, comp_id, t_cat, t_uat, t_meta_j = tr
                    task = project.add_task(title=title, description=t_desc or "", priority=t_pri, component_id=comp_id, task_id=t_id)
                    task._status = TaskStatus.from_str(t_st)

                    task._created_at = t_cat
                    task._updated_at = t_uat

                    if deps_j:
                        task._dependencies = json.loads(deps_j)
                    if t_meta_j:
                        task._metadata = json.loads(t_meta_j)


                return project
            except Exception as ex:
                raise PersistenceCorruptionError(f"Failed to load project '{project_id}': {ex}")
            finally:
                conn.close()

    def save_plan(self, plan: Plan) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                meta = SecretRedactor.sanitize_dict(plan.metadata)
                cursor.execute("""
                INSERT OR REPLACE INTO plans (plan_id, project_id, objective, status, task_ids_json, created_at, updated_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """, (
                    plan.plan_id, plan.project_id, plan.objective, plan.status.value,
                    json.dumps(plan.task_ids), plan.created_at, plan.updated_at, json.dumps(meta)
                ))
                conn.commit()
            except sqlite3.DatabaseError as ex:
                raise PersistenceError(f"Failed to save plan '{plan.plan_id}': {ex}")
            finally:
                conn.close()

    def load_plan(self, plan_id: str) -> Optional[Plan]:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT project_id, objective, status, task_ids_json, created_at, updated_at, metadata_json FROM plans WHERE plan_id = ?;", (plan_id,))
                row = cursor.fetchone()
                if not row:
                    return None
                pid, obj, st, tids_j, cat, uat, meta_j = row
                return Plan(
                    plan_id=plan_id, project_id=pid, objective=obj,
                    task_ids=json.loads(tids_j) if tids_j else [],
                    status=PlanStatus(st), created_at=cat, updated_at=uat,
                    metadata=json.loads(meta_j) if meta_j else {}
                )
            except Exception as ex:
                raise PersistenceCorruptionError(f"Failed to load plan '{plan_id}': {ex}")
            finally:
                conn.close()

    def save_request(self, request: ServiceRequest, owner_principal_id: Optional[str] = None) -> None:
        if owner_principal_id and hasattr(request, 'owner_principal_id'):
            object.__setattr__(request, 'owner_principal_id', owner_principal_id)
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                meta = SecretRedactor.sanitize_dict(request.metadata)
                opts = SecretRedactor.sanitize_dict(request.options)
                cursor.execute("""
                INSERT OR REPLACE INTO service_requests (request_id, owner_principal_id, project_id, objective, workspace, status, created_at, metadata_json, options_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """, (
                    request.request_id, request.owner_principal_id, request.project_id,
                    request.objective, request.workspace, ServiceStatus.ACCEPTED.value,
                    request.created_at, json.dumps(meta, default=lambda x: x.to_dict() if hasattr(x, "to_dict") else str(x)), json.dumps(opts, default=lambda x: x.to_dict() if hasattr(x, "to_dict") else str(x))
                ))
                conn.commit()
            except sqlite3.DatabaseError as ex:
                raise PersistenceError(f"Failed to save request '{request.request_id}': {ex}")
            finally:
                conn.close()

    def update_request_status(self, request_id: str, status: ServiceStatus) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("UPDATE service_requests SET status = ? WHERE request_id = ?;", (status.value if isinstance(status, ServiceStatus) else str(status), request_id))
                conn.commit()
            except sqlite3.DatabaseError as ex:
                raise PersistenceError(f"Failed to update status for '{request_id}': {ex}")
            finally:
                conn.close()

    def load_request(self, request_id: str) -> Optional[ServiceRequest]:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT owner_principal_id, project_id, objective, workspace, status, created_at, metadata_json, options_json FROM service_requests WHERE request_id = ?;", (request_id,))
                row = cursor.fetchone()
                if not row:
                    return None
                owner, pid, obj, ws, st, cat, meta_j, opts_j = row
                return ServiceRequest(
                    request_id=request_id, objective=obj, workspace=ws, owner_principal_id=owner,
                    project_id=pid, metadata=json.loads(meta_j) if meta_j else {},
                    options=json.loads(opts_j) if opts_j else {}, created_at=cat
                )
            except Exception as ex:
                raise PersistenceCorruptionError(f"Failed to load request '{request_id}': {ex}")
            finally:
                conn.close()

    def save_response(self, response: ServiceResponse) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("""
                INSERT OR REPLACE INTO service_responses (request_id, project_id, status, success, summary, plan_id, task_results_json, verification_results_json, errors_json, started_at, finished_at, duration_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """, (
                    response.request_id, response.project_id, response.status.value,
                    1 if response.success else 0, response.summary, response.plan_id,
                    json.dumps(response.task_results), json.dumps(response.verification_results),
                    json.dumps(response.errors), response.started_at, response.finished_at, response.duration_ms
                ))
                conn.commit()
            except sqlite3.DatabaseError as ex:
                raise PersistenceError(f"Failed to save response '{response.request_id}': {ex}")
            finally:
                conn.close()

    def load_response(self, request_id: str) -> Optional[ServiceResponse]:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT project_id, status, success, summary, plan_id, task_results_json, verification_results_json, errors_json, started_at, finished_at, duration_ms FROM service_responses WHERE request_id = ?;", (request_id,))
                row = cursor.fetchone()
                if not row:
                    return None
                pid, st, succ, summ, plan_id, tr_j, vr_j, errs_j, sat, fat, dur = row
                req = self.load_request(request_id)
                obj = req.objective if req else ""
                return ServiceResponse(
                    request_id=request_id, project_id=pid or "", status=ServiceStatus(st),
                    success=bool(succ), objective=obj, summary=summ or "", plan_id=plan_id,
                    task_results=json.loads(tr_j) if tr_j else {},
                    verification_results=json.loads(vr_j) if vr_j else {},
                    errors=json.loads(errs_j) if errs_j else [],
                    started_at=sat or "", finished_at=fat or "", duration_ms=dur or 0
                )
            except Exception as ex:
                raise PersistenceCorruptionError(f"Failed to load response '{request_id}': {ex}")
            finally:
                conn.close()

    def save_event(self, event: ServiceEvent) -> None:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                payload = SecretRedactor.sanitize_dict(event.payload)
                cursor.execute("""
                INSERT OR REPLACE INTO service_events (request_id, sequence, event_type, timestamp, project_id, task_id, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?);
                """, (
                    event.request_id, event.sequence,
                    event.event_type.value if isinstance(event.event_type, ServiceEventType) else str(event.event_type),
                    event.timestamp, event.project_id, event.task_id, json.dumps(payload)
                ))
                conn.commit()
            except sqlite3.DatabaseError as ex:
                raise PersistenceError(f"Failed to save event '{event.request_id}:{event.sequence}': {ex}")
            finally:
                conn.close()

    def load_events(self, request_id: str, after_sequence: Optional[int] = None) -> List[ServiceEvent]:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                if after_sequence is not None:
                    cursor.execute("SELECT request_id, sequence, event_type, timestamp, project_id, task_id, payload_json FROM service_events WHERE request_id = ? AND sequence > ? ORDER BY sequence ASC;", (request_id, after_sequence))
                else:
                    cursor.execute("SELECT request_id, sequence, event_type, timestamp, project_id, task_id, payload_json FROM service_events WHERE request_id = ? ORDER BY sequence ASC;", (request_id,))

                rows = cursor.fetchall()
                events = []
                for r in rows:
                    req_id, seq, etype_str, ts, pid, tid, p_json = r
                    etype = ServiceEventType(etype_str) if etype_str in ServiceEventType._value2member_map_ else ServiceEventType.REQUEST_ACCEPTED
                    payload = json.loads(p_json) if p_json else {}
                    events.append(ServiceEvent(
                        event_id=f"{req_id}-{seq}", request_id=req_id, sequence=seq,
                        event_type=etype, timestamp=ts, project_id=pid, task_id=tid, payload=payload
                    ))
                return events
            except Exception as ex:
                raise PersistenceCorruptionError(f"Failed to load events for '{request_id}': {ex}")
            finally:
                conn.close()

    def recover_interrupted_requests(self) -> int:
        with self._lock:
            conn = self._get_connection()
            try:
                cursor = conn.cursor()
                non_terminal = [
                    ServiceStatus.ACCEPTED.value, ServiceStatus.PLANNING.value,
                    ServiceStatus.RUNNING.value, ServiceStatus.VERIFYING.value
                ]
                cursor.execute(f"SELECT request_id, project_id, objective, metadata_json FROM service_requests WHERE status IN ({','.join('?'*len(non_terminal))});", non_terminal)
                rows = cursor.fetchall()
                recovered_count = 0
                for r in rows:
                    req_id, pid, obj, meta_j = r
                    meta = json.loads(meta_j) if meta_j else {}
                    meta["recovered_after_restart"] = True

                    cursor.execute("UPDATE service_requests SET status = ?, metadata_json = ? WHERE request_id = ?;", (ServiceStatus.CANCELLED.value, json.dumps(meta), req_id))

                    res = ServiceResponse(
                        request_id=req_id, project_id=pid or "", status=ServiceStatus.CANCELLED,
                        success=False, objective=obj, summary="Execution was interrupted by process restart and safely cancelled.",
                        errors=[{"code": "ERR_INTERRUPTED_BY_RESTART", "message": "Runtime restarted during active processing."}]
                    )
                    cursor.execute("""
                    INSERT OR REPLACE INTO service_responses (request_id, project_id, status, success, summary, plan_id, task_results_json, verification_results_json, errors_json, started_at, finished_at, duration_ms)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """, (
                        res.request_id, res.project_id, res.status.value, 0, res.summary, res.plan_id,
                        json.dumps(res.task_results), json.dumps(res.verification_results), json.dumps(res.errors),
                        res.started_at, res.finished_at, res.duration_ms
                    ))
                    recovered_count += 1

                conn.commit()
                return recovered_count
            except sqlite3.DatabaseError as ex:
                raise PersistenceError(f"Failed to recover interrupted requests: {ex}")
            finally:
                conn.close()
