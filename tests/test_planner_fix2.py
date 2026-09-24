from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from ada.core.llm_client import LLMClient
from ada.domain.goal import Goal
from ada.planning.planner import QwenPlanner



class TestQwenPlannerFix2(unittest.TestCase):

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name).resolve()
        (self.workspace / "calculator.py").write_text("def is_even(n):\n    return n % 2 == 0\n")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_fix_2_combines_extra_context_and_context_builder(self) -> None:
        """FIX 2: Verify QwenPlanner.plan combines extra_context and context_builder summary."""
        mock_llm = MagicMock(spec=LLMClient)
        mock_llm.generate.return_value = '{"goal": "test", "steps": []}'

        mock_cb = MagicMock()
        mock_cb.build_context_summary.return_value = "[CONTEXT_BUILDER_WORKSPACE_SUMMARY]"

        planner = QwenPlanner(llm_client=mock_llm, workspace=self.workspace, context_builder=mock_cb)

        extra_ctx = "User: Hello from turn 1"
        planner.plan(Goal.construct("Fix bug in calculator.py"), extra_context=extra_ctx)

        # 1. context_builder is invoked when extra_context exists
        mock_cb.build_context_summary.assert_called_once_with("Fix bug in calculator.py")

        # Get prompt passed to llm_client.generate
        prompt_sent = mock_llm.generate.call_args[0][0]

        # 2. Result of context_builder appears in prompt
        self.assertIn("[CONTEXT_BUILDER_WORKSPACE_SUMMARY]", prompt_sent)

        # 3. extra_context also appears in prompt
        self.assertIn("User: Hello from turn 1", prompt_sent)

    def test_fix_2_only_extra_context_without_context_builder(self) -> None:
        """FIX 2: If no context_builder (or empty summary), extra_context is used alone."""
        mock_llm = MagicMock(spec=LLMClient)
        mock_llm.generate.return_value = '{"goal": "test", "steps": []}'

        planner = QwenPlanner(llm_client=mock_llm, workspace=self.workspace, context_builder=None)
        # Force context_builder to None
        planner.context_builder = None

        extra_ctx = "User: Conversation history only"
        planner.plan(Goal.construct("Fix bug"), extra_context=extra_ctx)

        prompt_sent = mock_llm.generate.call_args[0][0]
        self.assertIn("User: Conversation history only", prompt_sent)

    def test_fix_2_only_context_builder_without_extra_context(self) -> None:
        """FIX 2: If no extra_context, context_builder summary is used alone."""
        mock_llm = MagicMock(spec=LLMClient)
        mock_llm.generate.return_value = '{"goal": "test", "steps": []}'

        mock_cb = MagicMock()
        mock_cb.build_context_summary.return_value = "[ONLY_WORKSPACE_SUMMARY]"

        planner = QwenPlanner(llm_client=mock_llm, workspace=self.workspace, context_builder=mock_cb)

        planner.plan(Goal.construct("Fix bug"), extra_context="")

        mock_cb.build_context_summary.assert_called_once_with("Fix bug")

        prompt_sent = mock_llm.generate.call_args[0][0]
        self.assertIn("[ONLY_WORKSPACE_SUMMARY]", prompt_sent)


if __name__ == "__main__":
    unittest.main()
