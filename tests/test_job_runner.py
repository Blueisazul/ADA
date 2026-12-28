"""
Tests for Phase 2.1 Persistent JobRunner, Sequenced EventLog, Cancellation, and Crash Recovery.
Uses real SQLiteSessionStore and HostController (no SQLite mocks).
"""

from __future__ import annotations

from pathlib import Path
import threading
import time
from typing import Iterator
import pytest

from ada.agent.loop import AgentLoop
from ada.core.controller import HostController
from ada.core.jobs import JobRecord, JobRunner, JobStatus
from ada.core.router import ExecutionRouter
from ada.domain.intent import ExecutionIntent, IntentMode
from ada.domain.plan import PlanStep, StructuredPlan
from ada.events.stream import EventStream
from ada.events.types import EventType
from ada.models.base import ModelResponse, StreamChunk
from ada.orchestrator import PlanDrivenOrchestrator
from ada.planning.models import PlanState
from ada.planning.validator import PlanValidator
from ada.security.permissions import Policy
from ada.sessions.sqlite import SQLiteSessionStore
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.registry import ToolRegistry
from ada.verification.engine import VerificationEngine


class _SlowStreamingModel:
    model = "slow-stream"

    def __init__(self, chunks: list[str], delay: float = 0.0) -> None:
        self.chunks = chunks
        self.delay = delay
        self.started_event = threading.Event()

    def complete(self, messages, tools=None, response_format=None) -> ModelResponse:
        return ModelResponse(text="".join(self.chunks), finish_reason="stop")

    def complete_stream(self, messages, tools=None, response_format=None) -> Iterator[StreamChunk]:
        self.started_event.set()
        for piece in self.chunks:
            if self.delay > 0:
                time.sleep(self.delay)
            yield StreamChunk(text_delta=piece, done=False)
        yield StreamChunk(done=True, response=ModelResponse(text="".join(self.chunks), finish_reason="stop"))

    def check_connection(self) -> None:
        return None


def _build_controller(tmp_path: Path, model: Any) -> HostController:
    store = SQLiteSessionStore(tmp_path / ".ada" / "sessions.sqlite3")
    event_stream = EventStream()
    registry = ToolRegistry()
    dispatcher = ToolDispatcher(
        registry=registry,
        policy=Policy(workspace_root=tmp_path),
        approvals=ApprovalManager(),
        audit=AuditLog(tmp_path / "audit.jsonl"),
    )
    loop = AgentLoop(
        model=model,
        dispatcher=dispatcher,
        workspace=str(tmp_path),
        event_stream=event_stream,
    )
    orchestrator = PlanDrivenOrchestrator(
        planner=None,
        agent_loop=loop,
        verification_engine=VerificationEngine(tmp_path),
        validator=PlanValidator(workspace=tmp_path, tool_registry=registry),
        workspace=tmp_path,
        session_store=store,
        event_stream=event_stream,
    )
    router = ExecutionRouter(loop=loop, orchestrator=orchestrator)
    return HostController(
        workspace_path=tmp_path,
        root_path=tmp_path,
        router=router,
        session_store=store,
        event_stream=event_stream,
    )


def test_job_runner_executes_persists_and_replays_events(tmp_path: Path):
    model = _SlowStreamingModel(["Hello ", "World"])
    controller = _build_controller(tmp_path, model)
    runner = JobRunner(controller, max_workers=2)
    try:
        state = controller.start_session(session_id="sess-job-1", mode="ASK")
        assert state.session_id == "sess-job-1"

        live_seq: list[tuple[int, str]] = []
        sub_id = runner.subscribe_sequenced(
            lambda seq, ev: live_seq.append((seq, ev.type.value)),
            session_id="sess-job-1",
        )

        job = runner.submit("sess-job-1", "explain hello")
        assert job.job_id.startswith("job_")

        done = runner.wait(job.job_id, timeout=10.0)
        runner.unsubscribe_sequenced(sub_id)

        assert done is not None
        assert done.status == JobStatus.COMPLETED
        assert done.result is not None
        assert done.result["output"] == "Hello World"

        # Verify persisted job in SQLite
        reloaded = runner.get_job(job.job_id)
        assert reloaded is not None
        assert reloaded.status == JobStatus.COMPLETED
        assert reloaded.started_at is not None
        assert reloaded.finished_at is not None

        # Verify sequenced event persistence and replay with after_sequence
        all_events = runner.get_events("sess-job-1", after_sequence=0)
        seqs = [e["sequence"] for e in all_events]
        assert seqs == sorted(seqs)
        assert len(set(seqs)) == len(seqs)

        types = [e["type"] for e in all_events]
        assert EventType.JOB_QUEUED.value in types
        assert EventType.JOB_STARTED.value in types
        assert EventType.TOKEN_DELTA.value in types
        assert EventType.JOB_COMPLETED.value in types

        mid_seq = seqs[len(seqs) // 2]
        replayed = runner.get_events("sess-job-1", after_sequence=mid_seq)
        assert all(e["sequence"] > mid_seq for e in replayed)
        assert len(replayed) == len(seqs) - (len(seqs) // 2 + 1)
        assert len(live_seq) > 0
    finally:
        runner.shutdown(wait=True)


def test_job_runner_cooperative_cancellation_in_flight(tmp_path: Path):
    model = _SlowStreamingModel(["chunk1", "chunk2", "chunk3", "chunk4", "chunk5"], delay=0.15)
    controller = _build_controller(tmp_path, model)
    runner = JobRunner(controller, max_workers=2)
    try:
        controller.start_session(session_id="sess-cancel-1", mode="ASK")
        job = runner.submit("sess-cancel-1", "long streaming response")

        assert model.started_event.wait(timeout=5.0)
        cancelled = runner.cancel(job.job_id)
        assert cancelled is True

        done = runner.wait(job.job_id, timeout=10.0)
        assert done is not None
        assert done.status == JobStatus.CANCELLED

        events = runner.get_events("sess-cancel-1", after_sequence=0)
        assert any(e["type"] == EventType.JOB_CANCELLED.value for e in events)
    finally:
        runner.shutdown(wait=True)


def test_job_runner_recovers_interrupted_jobs_and_runs_g3_reconciliation(tmp_path: Path):
    model = _SlowStreamingModel(["ok"])
    controller1 = _build_controller(tmp_path, model)
    controller1.start_session(session_id="sess-crash-1", mode="CODE")

    # Simulate an active RUNNING plan and a RUNNING job left over from a hard crash
    session = controller1.session_store.load("sess-crash-1")
    assert session is not None
    intent = ExecutionIntent(
        mode=IntentMode.MUTATION_GATED,
        read_only=False,
        mutation_allowed=True,
        approval_required=True,
        test_allowed=True,
        destructive_allowed=False,
        target_paths=("app.py",),
    )
    plan = StructuredPlan(
        plan_id="plan_crash_1",
        intent_id=intent.intent_id,
        goal="modify app.py",
        steps=[PlanStep(id="step_1", objective="edit", allowed_tools=["read_file"])],
        state=PlanState.RUNNING,
    )
    session.state.execution_intent = intent
    session.state.active_plan = plan
    controller1.session_store.save(session)

    orphan_job = JobRecord(
        job_id="job_orphan_1",
        session_id="sess-crash-1",
        prompt="modify app.py",
        status=JobStatus.RUNNING,
        started_at=time.time() - 30.0,
    )
    controller1.session_store.save_job(orphan_job.to_dict())

    # Simulate process restart with a brand new HostController and JobRunner
    controller2 = _build_controller(tmp_path, model)
    runner2 = JobRunner(controller2, max_workers=2, recover_on_start=True)
    try:
        assert len(runner2.recovered_jobs) == 1
        assert runner2.recovered_jobs[0].job_id == "job_orphan_1"
        assert runner2.recovered_jobs[0].status == JobStatus.FAILED
        assert runner2.recovered_jobs[0].error == "PROCESS_INTERRUPTED_AT_SHUTDOWN"

        persisted_job = runner2.get_job("job_orphan_1")
        assert persisted_job is not None
        assert persisted_job.status == JobStatus.FAILED

        # Verify G.3 reconciliation transitioned the RUNNING plan to FAILED fail-closed
        reconciled_session = controller2.session_store.load("sess-crash-1")
        assert reconciled_session is not None
        assert reconciled_session.state.active_plan is not None
        assert reconciled_session.state.active_plan.state == PlanState.FAILED
        assert reconciled_session.state.active_plan.metadata.get("cancellation_reason") == "PROCESS_INTERRUPTED_AT_SHUTDOWN"
        assert "recovery_proposal" in reconciled_session.state.active_plan.metadata
    finally:
        runner2.shutdown(wait=True)


def test_job_runner_rejects_unknown_session(tmp_path: Path):
    controller = _build_controller(tmp_path, _SlowStreamingModel(["x"]))
    runner = JobRunner(controller, max_workers=1)
    try:
        with pytest.raises(ValueError, match="Session not found"):
            runner.submit("nonexistent-session", "hello")
    finally:
        runner.shutdown(wait=True)
