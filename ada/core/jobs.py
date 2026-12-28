"""
ADA 0.4 Persistent Asynchronous JobRunner (Phase 2.1).
Executes HostController.send_message() asynchronously in a managed thread pool,
persisting job lifecycle and sequenced session events to SQLiteSessionStore,
supporting cooperative cancellation and crash recovery with G.3 reconciliation.
"""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from enum import Enum
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import uuid

from ada.core.controller import HostController, HostResult
from ada.events.models import Event
from ada.events.stream import SubscriptionHandle
from ada.events.types import EventType

logger = logging.getLogger("ada.jobs")


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class JobRecord:
    job_id: str
    session_id: str
    prompt: str
    status: JobStatus = JobStatus.QUEUED
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "session_id": self.session_id,
            "prompt": self.prompt,
            "status": self.status.value if isinstance(self.status, JobStatus) else str(self.status),
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "result": self.result,
            "error": self.error,
            "metadata": dict(self.metadata or {}),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> JobRecord:
        raw_status = data.get("status", JobStatus.QUEUED.value)
        status = raw_status if isinstance(raw_status, JobStatus) else JobStatus(str(raw_status))
        return cls(
            job_id=str(data["job_id"]),
            session_id=str(data["session_id"]),
            prompt=str(data.get("prompt", "")),
            status=status,
            created_at=float(data.get("created_at", time.time())),
            started_at=float(data["started_at"]) if data.get("started_at") is not None else None,
            finished_at=float(data["finished_at"]) if data.get("finished_at") is not None else None,
            result=data.get("result"),
            error=data.get("error"),
            metadata=dict(data.get("metadata") or {}),
        )


class JobRunner:
    """
    Asynchronous job execution layer strictly over HostController.
    Does not create a second agent loop or orchestrator; delegates execution to
    HostController.send_message() while adding durable SQLite job tracking,
    sequenced event persistence/replay, cooperative cancellation, and crash recovery.
    """

    def __init__(
        self,
        controller: HostController,
        max_workers: int = 4,
        persist_events: bool = True,
        recover_on_start: bool = True,
    ) -> None:
        self.controller = controller
        self.store = controller.session_store
        self.persist_events = persist_events
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="ada-job")
        self._lock = threading.RLock()
        self._session_locks: Dict[str, threading.Lock] = {}
        self._futures: Dict[str, Future[JobRecord]] = {}
        self._cancel_flags: Dict[str, threading.Event] = {}
        self._seq_subscribers: Dict[str, Tuple[Optional[str], Callable[[int, Event], None]]] = {}
        self._in_memory_seq = 0

        self._event_sub: Optional[SubscriptionHandle] = self.controller.subscribe(self._on_event)

        self.recovered_jobs: List[JobRecord] = []
        if recover_on_start:
            self.recovered_jobs = self.recover_interrupted_jobs()

    def _on_event(self, event: Event) -> None:
        seq: int
        if self.persist_events and hasattr(self.store, "append_session_event"):
            try:
                seq = self.store.append_session_event(
                    event_id=event.event_id,
                    session_id=event.session_id,
                    event_type=event.type.value if isinstance(event.type, EventType) else str(event.type),
                    payload=dict(event.payload or {}),
                    timestamp=event.timestamp,
                )
            except Exception as err:
                logger.error("Failed to persist session event %s: %s", event.event_id, err)
                with self._lock:
                    self._in_memory_seq += 1
                    seq = self._in_memory_seq
        else:
            with self._lock:
                self._in_memory_seq += 1
                seq = self._in_memory_seq

        with self._lock:
            subs = [
                cb
                for sid_filter, cb in self._seq_subscribers.values()
                if sid_filter is None or sid_filter == event.session_id
            ]
        for cb in subs:
            try:
                cb(seq, event)
            except Exception as err:
                logger.error("Sequenced event subscriber error: %s", err)

    def subscribe_sequenced(
        self,
        callback: Callable[[int, Event], None],
        session_id: Optional[str] = None,
    ) -> str:
        """Subscribes to real-time events with their assigned monotonic sequence number."""
        sub_id = f"seqsub_{uuid.uuid4().hex[:10]}"
        with self._lock:
            self._seq_subscribers[sub_id] = (session_id, callback)
        return sub_id

    def unsubscribe_sequenced(self, sub_id: str) -> None:
        with self._lock:
            self._seq_subscribers.pop(sub_id, None)

    def recover_interrupted_jobs(self) -> List[JobRecord]:
        """
        Marks any QUEUED/RUNNING jobs persisted before restart as FAILED and runs
        HostController G.3 session recovery for affected sessions.
        """
        if not hasattr(self.store, "mark_interrupted_jobs_failed"):
            return []
        raw_affected = self.store.mark_interrupted_jobs_failed("PROCESS_INTERRUPTED_AT_SHUTDOWN")
        recovered: List[JobRecord] = []
        reconciled_sessions: set[str] = set()
        for raw in raw_affected:
            rec = JobRecord.from_dict(raw)
            recovered.append(rec)
            if rec.session_id and rec.session_id not in reconciled_sessions:
                reconciled_sessions.add(rec.session_id)
                try:
                    loaded = self.store.load(rec.session_id)
                    if loaded is not None:
                        self.controller._recover_session_authorization(loaded)
                except Exception as err:
                    logger.warning("G.3 recovery failed for session %s: %s", rec.session_id, err)
            try:
                self.controller.event_stream.publish(
                    Event.create(
                        session_id=rec.session_id,
                        event_type=EventType.JOB_FAILED,
                        payload={
                            "job_id": rec.job_id,
                            "error": rec.error,
                            "recovered_after_restart": True,
                        },
                    )
                )
            except Exception:
                pass
        return recovered

    def _get_session_lock(self, session_id: str) -> threading.Lock:
        with self._lock:
            lock = self._session_locks.get(session_id)
            if lock is None:
                lock = threading.Lock()
                self._session_locks[session_id] = lock
            return lock

    def submit(
        self,
        session_id: str,
        prompt: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> JobRecord:
        """Queues a new asynchronous job for an existing session."""
        if session_id not in self.controller._active_sessions and self.store.load(session_id) is None:
            raise ValueError(f"Session not found: {session_id}")

        job_id = f"job_{uuid.uuid4().hex[:12]}"
        record = JobRecord(
            job_id=job_id,
            session_id=session_id,
            prompt=prompt,
            status=JobStatus.QUEUED,
            created_at=time.time(),
            metadata=dict(metadata or {}),
        )
        self.store.save_job(record.to_dict())

        cancel_event = threading.Event()
        with self._lock:
            self._cancel_flags[job_id] = cancel_event

        self.controller.event_stream.publish(
            Event.create(
                session_id=session_id,
                event_type=EventType.JOB_QUEUED,
                payload={"job_id": job_id, "prompt_preview": prompt[:200]},
            )
        )

        future = self._executor.submit(self._run_job, record, cancel_event)
        with self._lock:
            self._futures[job_id] = future
        return record

    def _run_job(self, record: JobRecord, cancel_event: threading.Event) -> JobRecord:
        session_lock = self._get_session_lock(record.session_id)
        with session_lock:
            if cancel_event.is_set():
                record.status = JobStatus.CANCELLED
                record.finished_at = time.time()
                self.store.save_job(record.to_dict())
                self.controller.event_stream.publish(
                    Event.create(
                        session_id=record.session_id,
                        event_type=EventType.JOB_CANCELLED,
                        payload={"job_id": record.job_id, "reason": "cancelled_before_start"},
                    )
                )
                return record

            record.status = JobStatus.RUNNING
            record.started_at = time.time()
            self.store.save_job(record.to_dict())
            self.controller.event_stream.publish(
                Event.create(
                    session_id=record.session_id,
                    event_type=EventType.JOB_STARTED,
                    payload={"job_id": record.job_id},
                )
            )

            try:
                host_result: HostResult = self.controller.send_message(record.session_id, record.prompt)
                record.result = asdict(host_result)
                record.finished_at = time.time()

                if cancel_event.is_set() or host_result.status == "cancelled":
                    record.status = JobStatus.CANCELLED
                    self.store.save_job(record.to_dict())
                    self.controller.event_stream.publish(
                        Event.create(
                            session_id=record.session_id,
                            event_type=EventType.JOB_CANCELLED,
                            payload={"job_id": record.job_id, "status": host_result.status},
                        )
                    )
                elif host_result.success:
                    record.status = JobStatus.COMPLETED
                    self.store.save_job(record.to_dict())
                    self.controller.event_stream.publish(
                        Event.create(
                            session_id=record.session_id,
                            event_type=EventType.JOB_COMPLETED,
                            payload={
                                "job_id": record.job_id,
                                "status": host_result.status,
                                "summary": host_result.summary,
                            },
                        )
                    )
                else:
                    record.status = JobStatus.FAILED
                    record.error = host_result.output or host_result.status
                    self.store.save_job(record.to_dict())
                    self.controller.event_stream.publish(
                        Event.create(
                            session_id=record.session_id,
                            event_type=EventType.JOB_FAILED,
                            payload={
                                "job_id": record.job_id,
                                "status": host_result.status,
                                "error": record.error,
                            },
                        )
                    )
            except Exception as err:
                record.status = JobStatus.FAILED
                record.finished_at = time.time()
                record.error = str(err)
                self.store.save_job(record.to_dict())
                self.controller.event_stream.publish(
                    Event.create(
                        session_id=record.session_id,
                        event_type=EventType.JOB_FAILED,
                        payload={"job_id": record.job_id, "error": str(err)},
                    )
                )
            finally:
                with self._lock:
                    self._cancel_flags.pop(record.job_id, None)
            return record

    def cancel(self, job_id: str) -> bool:
        """Requests cooperative cancellation of a queued or running job."""
        rec = self.get_job(job_id)
        if rec is None:
            return False
        if rec.status in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED):
            return False

        with self._lock:
            flag = self._cancel_flags.get(job_id)
            if flag is not None:
                flag.set()

        if rec.status == JobStatus.RUNNING:
            self.controller.cancel_execution(rec.session_id)
        elif rec.status == JobStatus.QUEUED:
            rec.status = JobStatus.CANCELLED
            rec.finished_at = time.time()
            self.store.save_job(rec.to_dict())
            self.controller.event_stream.publish(
                Event.create(
                    session_id=rec.session_id,
                    event_type=EventType.JOB_CANCELLED,
                    payload={"job_id": job_id, "reason": "cancelled_while_queued"},
                )
            )
        return True

    def get_job(self, job_id: str) -> Optional[JobRecord]:
        raw = self.store.get_job(job_id)
        return JobRecord.from_dict(raw) if raw else None

    def list_jobs(
        self,
        session_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 100,
    ) -> List[JobRecord]:
        rows = self.store.list_jobs(session_id=session_id, status=status, limit=limit)
        return [JobRecord.from_dict(r) for r in rows]

    def get_events(
        self,
        session_id: str,
        after_sequence: int = 0,
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        return self.store.list_session_events(
            session_id=session_id,
            after_sequence=after_sequence,
            limit=limit,
        )

    def wait(self, job_id: str, timeout: float = 30.0) -> Optional[JobRecord]:
        with self._lock:
            fut = self._futures.get(job_id)
        if fut is not None:
            try:
                return fut.result(timeout=timeout)
            except Exception:
                return self.get_job(job_id)
        return self.get_job(job_id)

    def shutdown(self, wait: bool = True) -> None:
        if self._event_sub is not None:
            self.controller.unsubscribe(self._event_sub)
            self._event_sub = None
        self._executor.shutdown(wait=wait)
