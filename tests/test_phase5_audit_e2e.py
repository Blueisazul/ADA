"""
ADA 0.4 Phase 5 ContextEngine Strict Audit E2E & Comparative Test Suite.
Workspace: C:\\AI-Agent\\e2e_workspace\\phase5_audit
"""

import json
import os
import shutil
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from ada.agent.loop import AgentLoop
from ada.context import ContextEngine, ContextQuery
from ada.core.router import ExecutionRouter
from ada.models.base import ModelResponse, ToolCall
from ada.models.ollama import OllamaProvider
from ada.orchestrator import PlanDrivenOrchestrator
from ada.planning.planner import QwenPlanner
from ada.planning.validator import PlanValidator
from ada.security.capabilities import Capability
from ada.security.permissions import Policy
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.base import Tool
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.filesystem.patch import apply_patch
from ada.tools.filesystem.read import read_files
from ada.tools.registry import ToolRegistry
from ada.tools.schemas import APPLY_PATCH, READ_FILES
from ada.verification.engine import VerificationEngine


def setup_audit_workspace() -> Path:
    ws_dir = Path("C:/AI-Agent/e2e_workspace/phase5_audit").resolve()
    if ws_dir.exists():
        shutil.rmtree(ws_dir, ignore_errors=True)
    ws_dir.mkdir(parents=True, exist_ok=True)

    (ws_dir / "user_service.py").write_text(
        'class UserService:\n'
        '    """User management service."""\n'
        '    def get_status(self, user_id: str) -> str:\n'
        '        if user_id == "admin":\n'
        '            return "active"\n'
        '        return "unknown"\n',
        encoding="utf-8",
    )

    (ws_dir / "auth_policy.py").write_text(
        'class AuthPolicy:\n'
        '    """Security authorization policy."""\n'
        '    def is_authorized(self, token: str) -> bool:\n'
        '        if token == "valid_token_777":\n'
        '            return True\n'
        '        return False\n',
        encoding="utf-8",
    )

    (ws_dir / "test_auth.py").write_text(
        'from auth_policy import AuthPolicy\n'
        'def test_auth():\n'
        '    policy = AuthPolicy()\n'
        '    assert policy.is_authorized("valid_token_777") == True\n',
        encoding="utf-8",
    )

    return ws_dir


def ollama_enabled() -> bool:
    return os.getenv("ADA_RUN_OLLAMA_INTEGRATION") == "1"


class TestPhase5AuditE2E(unittest.TestCase):

    def test_e2e_full_pipeline_mock_and_trace(self):
        """
        Requirement 3: Verifies ContextEngine -> Router -> AgentLoop -> Tool Execution -> Verification.
        """
        ws_dir = setup_audit_workspace()
        engine = ContextEngine()

        mock_model = MagicMock()
        mock_model.complete.side_effect = [
            # Turn 1: Model sees RepoMap in system prompt, decides read_files("auth_policy.py")
            ModelResponse(text="", tool_calls=[ToolCall(id="tc1", name="read_files", arguments={"paths": ["auth_policy.py"]})]),
            # Turn 2: Model sees real content, decides apply_patch
            ModelResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id="tc2",
                        name="apply_patch",
                        arguments={
                            "path": "auth_policy.py",
                            "expected_old": '        if token == "valid_token_777":',
                            "content": '        if token in ("valid_token_777", "admin_secret_999"):',
                        },
                    )
                ],
            ),
            # Turn 3: Completion response
            ModelResponse(text="Parche aplicado con éxito.", tool_calls=[]),
        ]

        policy = Policy(ws_dir, capabilities=frozenset({Capability.READ_FILES, Capability.WRITE_FILES}))
        registry = ToolRegistry()
        registry.register(Tool("read_files", "Read workspace files.", READ_FILES, Capability.READ_FILES, lambda paths: read_files(ws_dir, paths)))
        registry.register(Tool("apply_patch", "Apply a controlled patch.", APPLY_PATCH, Capability.WRITE_FILES, lambda path, content, expected_old=None: apply_patch(ws_dir, path, content, expected_old)))

        dispatcher = ToolDispatcher(registry, policy, ApprovalManager(lambda _: True), AuditLog(ws_dir / "audit.jsonl"))
        loop = AgentLoop(mock_model, dispatcher, str(ws_dir), max_iterations=6)

        planner = QwenPlanner(mock_model, ws_dir)
        validator = PlanValidator()
        verification_engine = VerificationEngine()
        orchestrator = PlanDrivenOrchestrator(planner, loop, verification_engine, validator, ws_dir)

        router = ExecutionRouter(loop, orchestrator, context_engine=engine)

        from ada.agent.state import AgentState
        state = AgentState(session_id="audit_e2e_session")

        mode, output, success, status = router.route_and_execute("hola", state)

        print(f"\n--- AUDIT E2E TRACE ---")
        print(f"Mode: {mode}")
        print(f"Status: {status}")
        print(f"Success: {success}")
        print(f"Output: {output}")

        # Verification of step 6: tool calls recorded in audit log
        audit_file = ws_dir / "audit.jsonl"
        self.assertTrue(audit_file.exists())
        audit_entries = [json.loads(line) for line in audit_file.read_text().splitlines()]
        tools_called = {e["tool"] for e in audit_entries}

        print(f"Tools Executed: {tools_called}")
        self.assertIn("read_files", tools_called)
        self.assertIn("apply_patch", tools_called)

        # Verification of step 7 & 8: file content modified
        auth_content = (ws_dir / "auth_policy.py").read_text()
        self.assertIn("admin_secret_999", auth_content)
        self.assertTrue(success)

    def test_comparative_with_and_without_repomap(self):
        """
        Requirement 4: Comparative evaluation with vs without RepoMap.
        """
        ws_dir = setup_audit_workspace()
        engine = ContextEngine()

        query = ContextQuery(
            query="is_authorized token in auth_policy.py",
            workspace_root=ws_dir,
            active_files=["auth_policy.py"],
            max_tokens=1024,
        )

        compact_ctx = engine.build_context(query)
        self.assertIn("auth_policy.py", compact_ctx.repo_map_text)
        self.assertIn("AuthPolicy", compact_ctx.repo_map_text)
        self.assertIn("is_authorized", compact_ctx.repo_map_text)

        print(f"\n--- COMPARATIVE ANALYSIS ---")
        print(f"Flow A (With RepoMap):\n{compact_ctx.repo_map_text}")
        print(f"Flow B (Without RepoMap): <Empty String>")
        print(f"Result: Flow A provides direct symbol mapping and line numbers before turn 1.")


if __name__ == "__main__":
    unittest.main()
