"""
ADA 0.5-H Context Engine Wiring Integration Tests.
Verifies end-to-end integration between ContextEngine, ContextBuilder adapter,
StructuredPlanner, and PlanDrivenOrchestrator / AgentLoop.
"""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from ada.context.engine import ContextEngine
from ada.context.models import ContextQuery, CompactContext
from ada.core.context import ContextBuilder
from ada.domain.goal import Goal
from ada.planning.planner import StructuredPlanner

from ada.planning.models import StructuredPlan
from ada.planning.policy import extract_execution_intent, ExecutionIntent
from ada.orchestrator import PlanDrivenOrchestrator, OrchestratorResult
from ada.agent.state import AgentState
from ada.models.base import ModelProvider, ModelResponse
from ada.models.capabilities import ModelCapabilities


class DummyModelProvider(ModelProvider):
    model: str = "dummy"

    def __init__(self):
        self.capabilities = ModelCapabilities(tool_calling=True, structured_output=True)

    def complete(self, messages, tools=None, response_format=None):
        return ModelResponse(
            text='{"goal": "Test task", "steps": [{"id": "step_1", "objective": "Inspect code", "allowed_tools": ["read_files", "search"], "affected_paths": ["calculator.py"], "verification_criteria": ["Checked behavior"]}]}',
            tool_calls=(),
            finish_reason="stop",
        )


class TestContextEngineWiring(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name).resolve()

        # Create sample files
        (self.workspace / "calculator.py").write_text(
            "class Calculator:\n    def add(self, a, b):\n        return a + b\n    def divide(self, a, b):\n        return a / b\n",
            encoding="utf-8",
        )
        (self.workspace / "utils.py").write_text(
            "def format_result(val):\n    return f'Result: {val}'\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_context_builder_summary_adapter(self):
        """ContextBuilder.build_context_summary() delegates to ContextEngine and returns RepoMap text."""
        builder = ContextBuilder(self.workspace)
        summary = builder.build_context_summary("Fix calculator divide")
        self.assertIn("=== PROJECT REPO MAP ===", summary)
        self.assertIn("calculator.py", summary)
        self.assertIn("class Calculator", summary)
        self.assertIn("def divide", summary)

    def test_planner_receated_context_via_context_builder(self):
        """StructuredPlanner uses ContextBuilder adapter to populate prompt context."""
        mock_model = DummyModelProvider()
        builder = ContextBuilder(self.workspace)
        planner = StructuredPlanner(model_or_llm_client=mock_model, workspace=self.workspace, context_builder=builder)

        plan = planner.plan(Goal.construct("Fix divide by zero in calculator.py"))

        self.assertIsInstance(plan, StructuredPlan)
        self.assertEqual(len(plan.steps), 1)

    def test_orchestrator_wires_context_engine_to_planner_and_agent(self):
        """PlanDrivenOrchestrator generates ContextQuery -> CompactContext and passes repo_map_text to Planner and AgentLoop."""
        mock_model = DummyModelProvider()
        planner = StructuredPlanner(model_or_llm_client=mock_model, workspace=self.workspace)

        mock_agent_loop = MagicMock()
        mock_agent_loop.run.return_value = "Execution finished"
        mock_agent_loop.workspace = str(self.workspace)
        mock_agent_loop._active_state = AgentState()

        from ada.verification.engine import VerificationCheckResult
        mock_verification_engine = MagicMock()
        v_res = MagicMock()
        v_res.passed = True
        v_res.summary = "All checks passed"
        v_res.checks = [
            VerificationCheckResult(
                check_id="chk_ctx",
                name="File Exists: calculator.py",
                passed=True,
                required=True,
                details="exists",
                metadata={"criterion_id": "crit_ctx_1"},
            )
        ]
        mock_verification_engine.verify.return_value = v_res

        mock_validator = MagicMock()
        mock_validator.validate.return_value = None

        orchestrator = PlanDrivenOrchestrator(
            planner=planner,
            agent_loop=mock_agent_loop,
            verification_engine=mock_verification_engine,
            validator=mock_validator,
            workspace=self.workspace,
        )

        intent = extract_execution_intent("inspect calculator.py", active_mode="ASK")
        res = orchestrator.run_planned_task("Fix divide by zero calculator.py", execution_intent=intent)

        self.assertTrue(res.success)
        # Assert AgentLoop.run was called with project_context containing RepoMap
        mock_agent_loop.run.assert_called_once()
        _, kwargs = mock_agent_loop.run.call_args
        self.assertIn("project_context", kwargs)
        self.assertIn("=== PROJECT REPO MAP ===", kwargs["project_context"])
        self.assertIn("calculator.py", kwargs["project_context"])

    def test_cache_invalidation_reflects_workspace_mutations(self):
        """Modifying a file on disk causes MetadataCache miss on next scan pass."""
        engine = ContextEngine()
        q = ContextQuery(query="test", workspace_root=self.workspace, max_tokens=1024)

        ctx1 = engine.build_context(q)
        self.assertIn("def divide", ctx1.repo_map_text)

        # Mutate file on disk
        (self.workspace / "calculator.py").write_text(
            "class Calculator:\n    def multiply(self, a, b):\n        return a * b\n",
            encoding="utf-8",
        )

        ctx2 = engine.build_context(q)
        self.assertIn("def multiply", ctx2.repo_map_text)
        self.assertNotIn("def divide", ctx2.repo_map_text)
        # Miss count increased due to modified mtime_ns / size
        self.assertGreater(engine.cache.misses, 0)

    def test_agent_loop_internal_type_error_single_invocation(self):
        """Internal TypeError raised inside AgentLoop.run() MUST NOT trigger re-execution."""
        mock_model = DummyModelProvider()
        planner = StructuredPlanner(model_or_llm_client=mock_model, workspace=self.workspace)

        mock_agent_loop = MagicMock()
        mock_agent_loop.run.side_effect = TypeError("Internal tool execution TypeError")
        mock_agent_loop.workspace = str(self.workspace)

        mock_verification_engine = MagicMock()
        mock_validator = MagicMock()

        orchestrator = PlanDrivenOrchestrator(
            planner=planner,
            agent_loop=mock_agent_loop,
            verification_engine=mock_verification_engine,
            validator=mock_validator,
            workspace=self.workspace,
        )

        intent = extract_execution_intent("inspect calculator.py", active_mode="ASK")
        with self.assertRaises(TypeError):
            orchestrator.run_planned_task("Inspect calculator.py", execution_intent=intent)

        # Assert AgentLoop.run was invoked EXACTLY ONCE
        self.assertEqual(mock_agent_loop.run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
