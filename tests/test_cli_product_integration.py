import json
from pathlib import Path
import tempfile
import unittest

from ada.agent.loop import AgentLoop
from ada.agent.state import AgentState
from ada.application import build_application, build_orchestrated_application
from ada.models.base import ModelProvider, ModelResponse
from ada.orchestrator import PlanDrivenOrchestrator, OrchestratorResult
from ada.planning.adapter import ProviderLLMClientAdapter
from ada.planning.planner import QwenPlanner
from ada.planning.policy import should_plan, extract_conversation_context
from ada.planning.validator import PlanValidator
from ada.verification.engine import VerificationEngine


class MockModelProvider(ModelProvider):
    """Mock model provider returning deterministic JSON for planning or simple chat responses."""
    def __init__(self) -> None:
        self.completion_calls = []

    def complete(self, messages, tools=None) -> ModelResponse:
        self.completion_calls.append({"messages": messages, "tools": tools})
        last_msg = messages[-1]["content"] if messages else ""

        # If call looks like a planning prompt
        if "Produce the JSON plan now" in last_msg or "SYSTEM_PLANNING_PROMPT" in last_msg or "Lead Planning Agent" in last_msg:
            plan_json = json.dumps({
                "goal": "Fix issues in workspace",
                "steps": [
                    {
                        "id": "step_1",
                        "objective": "Inspect workspace files",
                        "dependencies": [],
                        "allowed_tools": ["list_files", "read_files"],
                        "affected_paths": ["calculator.py"],
                        "verification_criteria": ["File inspected"],
                    }
                ]
            })
            return ModelResponse(text=f"```json\n{plan_json}\n```")

        # Conversational or step execution response
        return ModelResponse(text="Analysis complete. Everything looks good.")

    def check_connection() -> bool:
        return True


class TestProductIntegration(unittest.TestCase):

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name).resolve()
        (self.workspace / "calculator.py").write_text("def is_even(n):\n    return n % 2 == 0\n")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_01_build_application_backward_compatibility(self) -> None:
        """TEST 1: build_application() maintains 100% backward compatibility returning (AgentLoop, Path)."""
        app, ws = build_application(workspace_override=self.workspace)
        self.assertIsInstance(app, AgentLoop)
        self.assertIsInstance(ws, Path)
        self.assertEqual(ws, self.workspace)

    def test_02_direct_query_uses_agent_loop(self) -> None:
        """TEST 2: Direct conversational query bypasses Orchestrator and uses AgentLoop."""
        prompt_1 = "Hola, ¿quién eres?"
        prompt_2 = "¿Qué es una función pura en Python?"

        self.assertFalse(should_plan(prompt_1))
        self.assertFalse(should_plan(prompt_2))

        mock_model = MockModelProvider()
        app, ws = build_application(workspace_override=self.workspace)
        app.model = mock_model

        state = AgentState()
        output = app.run(prompt_1, state=state)
        self.assertIn("Analysis complete", output)
        self.assertEqual(len(state.messages), 3) # System, User, Assistant

    def test_03_engineering_task_enters_orchestrator(self) -> None:
        """TEST 3: Code/file modification task enters PlanDrivenOrchestrator."""
        task_prompt_1 = "Inspecciona calculator.py, encuentra el error en is_even, corrígelo y ejecuta los tests."
        task_prompt_2 = "Fix the bug in divides function in math.py"

        self.assertTrue(should_plan(task_prompt_1))
        self.assertTrue(should_plan(task_prompt_2))

    def test_fix_1_should_plan_false_positives(self) -> None:
        """FIX 1: Verify should_plan policy correctly handles false positives and true engineering tasks."""
        self.assertFalse(should_plan("¿Qué es Python?"))
        self.assertFalse(should_plan("Explícame Python"))
        self.assertFalse(should_plan("¿Qué hace este código?"))

        self.assertTrue(should_plan("Corrige calculator.py"))
        self.assertTrue(should_plan("Modifica src/calculator.py"))
        self.assertTrue(should_plan("Revisa test_calculator.py y corrige el bug"))
        self.assertTrue(should_plan("Implementa la función en calculator.py"))

    def test_04_orchestrator_receives_correct_components(self) -> None:
        """TEST 4: build_orchestrated_application connects production components properly."""
        orchestrator, loop, ws = build_orchestrated_application(workspace_override=self.workspace)

        self.assertIsInstance(orchestrator, PlanDrivenOrchestrator)
        self.assertIsInstance(loop, AgentLoop)
        self.assertEqual(ws, self.workspace)

        self.assertIsInstance(orchestrator.planner, QwenPlanner)
        self.assertIsInstance(orchestrator.validator, PlanValidator)
        self.assertIsInstance(orchestrator.verification_engine, VerificationEngine)
        self.assertIs(orchestrator.agent_loop, loop)
        self.assertEqual(orchestrator.workspace, self.workspace)
        self.assertIsInstance(orchestrator.planner.llm_client, ProviderLLMClientAdapter)

    def test_05_session_history_preserved_between_turns(self) -> None:
        """TEST 5: Session history is preserved across direct chat and planned task turns."""
        mock_model = MockModelProvider()
        orchestrator, loop, ws = build_orchestrated_application(workspace_override=self.workspace)
        loop.model = mock_model
        orchestrator.planner.llm_client.provider = mock_model

        state = AgentState()

        # Turn 1: Direct Chat
        chat_prompt = "Hola, me llamo Sant1"
        loop.run(chat_prompt, state=state)
        self.assertTrue(any("Sant1" in str(m.get("content")) for m in state.messages))

        # Check extracted context before Turn 2
        ctx = extract_conversation_context(state)
        self.assertIn("Sant1", ctx)

        from ada.verification.engine import VerificationSpec, FileExistsCheck
        # Turn 2: Planned Task
        task_prompt = "Corregir el bug en calculator.py"
        res = orchestrator.run_planned_task(
            task_prompt,
            state=state,
            verification_specs={"step_1": VerificationSpec([FileExistsCheck("calculator.py")])},
        )
        self.assertTrue(res.success)

        # Verify messages from both Turn 1 and Turn 2 steps are preserved
        all_text = " ".join(str(m.get("content")) for m in state.messages)
        self.assertIn("Sant1", all_text)
        self.assertIn("Corregir el bug", all_text)

    def test_06_planned_task_returns_orchestrator_result(self) -> None:
        """TEST 6: Planned task execution returns a complete OrchestratorResult object."""
        mock_model = MockModelProvider()
        orchestrator, loop, ws = build_orchestrated_application(workspace_override=self.workspace)
        loop.model = mock_model
        orchestrator.planner.llm_client.provider = mock_model

        from ada.verification.engine import VerificationSpec, FileExistsCheck
        state = AgentState()
        result = orchestrator.run_planned_task(
            "Arreglar calculator.py y ejecutar tests",
            state=state,
            verification_specs={"step_1": VerificationSpec([FileExistsCheck("calculator.py")])},
        )

        self.assertIsInstance(result, OrchestratorResult)
        self.assertTrue(result.success)
        self.assertIsNotNone(result.executed_plan)
        self.assertIn("step_1", result.step_results)
        self.assertEqual(result.revisions_count, 0)


if __name__ == "__main__":
    unittest.main()
