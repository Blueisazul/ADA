import os
from pathlib import Path
import shutil
import tempfile
import unittest
from typing import Any

from ada.checkpoint.manager import CheckpointManager
from ada.checkpoint.models import FileOperation
from ada.events.stream import EventStream
from ada.events.types import EventType
from ada.orchestrator import PlanDrivenOrchestrator
from ada.planning.models import PlanStep, StructuredPlan
from ada.planning.planner import QwenPlanner
from ada.planning.validator import PlanValidator
from ada.security.permissions import Policy
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.registry import ToolRegistry
from ada.verification.engine import FileExistsCheck, VerificationEngine, VerificationSpec


class DummyPlanner:
    def __init__(self, step: PlanStep) -> None:
        self.step = step

    def plan(self, goal: Any, extra_context: str = "", execution_intent: Any = None) -> StructuredPlan:
        statement = goal.statement if hasattr(goal, "statement") else str(goal)
        meta = {"goal_domain": goal.to_dict(), "goal_hash": goal.goal_hash} if hasattr(goal, "to_dict") else {}
        return StructuredPlan(plan_id="p1", goal=statement, steps=[self.step], metadata=meta)

    def replan(self, previous_plan: Any, failed_step: Any, evidence: str = "", reason: str = "", goal: Any = None) -> StructuredPlan:
        raise RuntimeError("Replan exhausted in test")


class DummyAgentLoop:
    def __init__(self, action_fn: Any) -> None:
        self.action_fn = action_fn
        self._active_state = None

    def run(self, objective: str, state: Any = None) -> str:
        if self.action_fn:
            self.action_fn()
        return "Agent finished task"


class DummyValidator:
    def validate(self, plan: Any) -> None:
        pass


class TestCheckpointE2E(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.mkdtemp(prefix="test_e2e_cp_")
        self.workspace = Path(self.tmp_dir).resolve()
        (self.workspace / ".git").mkdir(parents=True, exist_ok=True)
        (self.workspace / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

        self.event_stream = EventStream()
        self.emitted_events = []
        self.event_stream.subscribe(lambda evt: self.emitted_events.append(evt))

        self.checkpoint_manager = CheckpointManager(self.workspace, event_stream=self.event_stream)

        # ToolDispatcher setup with checkpoint boundary
        self.registry = ToolRegistry()
        self.policy = Policy(self.workspace)
        self.approvals = ApprovalManager()
        self.audit = AuditLog(self.workspace / "audit.log")
        self.dispatcher = ToolDispatcher(
            registry=self.registry,
            policy=self.policy,
            approvals=self.approvals,
            audit=self.audit,
            checkpoint_manager=self.checkpoint_manager,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_scenario_a_verification_pass_finalizes_checkpoint(self) -> None:
        file_a = self.workspace / "a.py"
        file_a.write_text("print('initial')", encoding="utf-8")

        def agent_action():
            self.checkpoint_manager.prepare_mutation(path="a.py")
            file_a.write_text("print('pass_modified')", encoding="utf-8")
            self.checkpoint_manager.record_post_mutation(path="a.py", operation=FileOperation.MODIFIED)

        step = PlanStep(id="step_a", objective="Modify a.py", affected_paths=["a.py"])
        planner = DummyPlanner(step)
        agent_loop = DummyAgentLoop(agent_action)
        v_engine = VerificationEngine()
        validator = DummyValidator()

        orchestrator = PlanDrivenOrchestrator(
            planner=planner,
            agent_loop=agent_loop,
            verification_engine=v_engine,
            validator=validator,
            workspace=self.workspace,
            max_plan_revisions=0,
            event_stream=self.event_stream,
            checkpoint_manager=self.checkpoint_manager,
        )

        res = orchestrator.run_planned_task("Task A")
        self.assertTrue(res.success)
        self.assertEqual(file_a.read_text(encoding="utf-8"), "print('pass_modified')")

        # Verify CHECKPOINT_CREATED event emitted
        cp_events = [e for e in self.emitted_events if e.type == EventType.CHECKPOINT_CREATED]
        self.assertEqual(len(cp_events), 1)


    def test_scenario_b_verification_fail_rolls_back_original_state(self) -> None:
        file_b = self.workspace / "b.py"
        file_b.write_text("print('b_original')", encoding="utf-8")

        def agent_action():
            self.checkpoint_manager.prepare_mutation(path="b.py")
            file_b.write_text("print('b_fail_modified')", encoding="utf-8")
            self.checkpoint_manager.record_post_mutation(path="b.py", operation=FileOperation.MODIFIED)

        step = PlanStep(id="step_b", objective="Modify b.py", affected_paths=["non_existent_check.py"])
        planner = DummyPlanner(step)
        agent_loop = DummyAgentLoop(agent_action)
        v_engine = VerificationEngine()
        validator = DummyValidator()

        orchestrator = PlanDrivenOrchestrator(
            planner=planner,
            agent_loop=agent_loop,
            verification_engine=v_engine,
            validator=validator,
            workspace=self.workspace,
            max_plan_revisions=0,
            event_stream=self.event_stream,
            checkpoint_manager=self.checkpoint_manager,
        )

        res = orchestrator.run_planned_task("Task B")
        self.assertFalse(res.success)
        # Verification failed -> Rollback restored original content
        self.assertEqual(file_b.read_text(encoding="utf-8"), "print('b_original')")

    def test_scenario_c_concurrent_edit_blocks_rollback(self) -> None:
        file_c = self.workspace / "c.py"
        file_c.write_text("print('c_init')", encoding="utf-8")

        def agent_action():
            self.checkpoint_manager.prepare_mutation(path="c.py")
            file_c.write_text("print('c_ada')", encoding="utf-8")
            self.checkpoint_manager.record_post_mutation(path="c.py", operation=FileOperation.MODIFIED)
            # External user modification post-ADA
            file_c.write_text("print('c_user_external')", encoding="utf-8")

        step = PlanStep(id="step_c", objective="Modify c.py", affected_paths=["non_existent.py"])
        planner = DummyPlanner(step)
        agent_loop = DummyAgentLoop(agent_action)
        v_engine = VerificationEngine()
        validator = DummyValidator()

        orchestrator = PlanDrivenOrchestrator(
            planner=planner,
            agent_loop=agent_loop,
            verification_engine=v_engine,
            validator=validator,
            workspace=self.workspace,
            max_plan_revisions=0,
            event_stream=self.event_stream,
            checkpoint_manager=self.checkpoint_manager,
        )

        res = orchestrator.run_planned_task("Task C")
        self.assertFalse(res.success)
        # Rollback blocked due to conflict, external edit preserved
        self.assertEqual(file_c.read_text(encoding="utf-8"), "print('c_user_external')")

    def test_scenario_d_ada_created_file_unlinked_on_fail(self) -> None:
        file_d = self.workspace / "d_new.py"

        def agent_action():
            self.checkpoint_manager.prepare_mutation(path="d_new.py")
            file_d.write_text("print('d_new')", encoding="utf-8")
            self.checkpoint_manager.record_post_mutation(path="d_new.py", operation=FileOperation.CREATED)

        step = PlanStep(id="step_d", objective="Create d_new.py", affected_paths=["non_existent.py"])
        planner = DummyPlanner(step)
        agent_loop = DummyAgentLoop(agent_action)
        v_engine = VerificationEngine()
        validator = DummyValidator()

        orchestrator = PlanDrivenOrchestrator(
            planner=planner,
            agent_loop=agent_loop,
            verification_engine=v_engine,
            validator=validator,
            workspace=self.workspace,
            max_plan_revisions=0,
            event_stream=self.event_stream,
            checkpoint_manager=self.checkpoint_manager,
        )

        res = orchestrator.run_planned_task("Task D")
        self.assertFalse(res.success)
        # File created by ADA unlinked
        self.assertFalse(file_d.exists())

    def test_scenario_e_user_dirty_file_restored_to_pre_ada_user_content(self) -> None:
        file_e = self.workspace / "e_dirty.py"
        file_e.write_text("# User dirty pre-ADA modification\nx = 10", encoding="utf-8")

        def agent_action():
            self.checkpoint_manager.prepare_mutation(path="e_dirty.py")
            file_e.write_text("# ADA modified dirty file\nx = 999", encoding="utf-8")
            self.checkpoint_manager.record_post_mutation(path="e_dirty.py", operation=FileOperation.MODIFIED)

        step = PlanStep(id="step_e", objective="Modify e_dirty.py", affected_paths=["non_existent.py"])
        planner = DummyPlanner(step)
        agent_loop = DummyAgentLoop(agent_action)
        v_engine = VerificationEngine()
        validator = DummyValidator()

        orchestrator = PlanDrivenOrchestrator(
            planner=planner,
            agent_loop=agent_loop,
            verification_engine=v_engine,
            validator=validator,
            workspace=self.workspace,
            max_plan_revisions=0,
            event_stream=self.event_stream,
            checkpoint_manager=self.checkpoint_manager,
        )

        res = orchestrator.run_planned_task("Task E")
        self.assertFalse(res.success)
        # Restored to user dirty pre-ADA content
        self.assertEqual(file_e.read_text(encoding="utf-8"), "# User dirty pre-ADA modification\nx = 10")

    def test_scenario_f_secret_mutation_blocked_before_disk_write(self) -> None:
        secret_f = self.workspace / ".env"
        secret_f.write_text("DB_PASS=12345", encoding="utf-8")

        self.checkpoint_manager.create_checkpoint("s1", "step_secret")
        prep = self.checkpoint_manager.prepare_mutation(path=".env")

        self.assertFalse(prep.success)
        self.assertEqual(prep.error, "MUTATION_BLOCKED_SECRET_BACKUP_FORBIDDEN")
        # Disk content remains original
        self.assertEqual(secret_f.read_text(encoding="utf-8"), "DB_PASS=12345")


if __name__ == "__main__":
    unittest.main()
