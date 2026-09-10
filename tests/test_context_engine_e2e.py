"""
ADA 0.4 Phase 5 ContextEngine Real E2E Test.
Demonstrates end-to-end integration using ExecutionRouter, ContextEngine, AgentLoop,
and Ollama model on a dedicated workspace at C:\\AI-Agent\\e2e_workspace\\.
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


def setup_e2e_workspace() -> Path:
    ws_dir = Path("C:/AI-Agent/e2e_workspace").resolve()
    if ws_dir.exists():
        shutil.rmtree(ws_dir, ignore_errors=True)
    ws_dir.mkdir(parents=True, exist_ok=True)

    (ws_dir / "auth.py").write_text(
        'class Authenticator:\n'
        '    """Authentication service for verifying user tokens."""\n'
        '    def authenticate(self, user: str, token: str) -> bool:\n'
        '        if token == "secret_token_123":\n'
        '            return True\n'
        '        return False\n',
        encoding="utf-8",
    )

    (ws_dir / "calculator.py").write_text(
        'class Calculator:\n'
        '    def add(self, a: int, b: int) -> int:\n'
        '        return a + b\n',
        encoding="utf-8",
    )

    return ws_dir


def ollama_enabled() -> bool:
    return os.getenv("ADA_RUN_OLLAMA_INTEGRATION") == "1"


class TestContextEngineE2E(unittest.TestCase):

    def test_context_engine_performance_and_metrics(self):
        ws_dir = setup_e2e_workspace()

        # 1. Cold Scan & Context Assembly Performance
        engine = ContextEngine()
        t0 = time.perf_counter()
        query = ContextQuery(
            query="fix authentication in auth.py module",
            workspace_root=ws_dir,
            active_files=["auth.py"],
            max_tokens=1024,
        )
        compact_ctx = engine.build_context(query)
        t_engine = (time.perf_counter() - t0) * 1000.0

        # Assert ContextEngine accuracy
        self.assertTrue(compact_ctx.repo_map_text.startswith("=== PROJECT REPO MAP ==="))
        self.assertIn("auth.py", compact_ctx.selected_files)
        self.assertIn("Authenticator", [s.name for s in compact_ctx.selected_symbols])
        self.assertLess(t_engine, 100.0)  # Must complete under 100ms

        # 2. Warm Cache Performance
        t_cache0 = time.perf_counter()
        compact_ctx2 = engine.build_context(query)
        t_cache = (time.perf_counter() - t_cache0) * 1000.0
        self.assertGreater(engine.cache.hits, 0)
        self.assertLess(t_cache, 50.0)  # Cache hit under 50ms

        print(f"\n--- ContextEngine E2E Performance Metrics ---")
        print(f"Files Discovered: {compact_ctx.files_discovered}")
        print(f"Build Time (Cold): {t_engine:.2f} ms")
        print(f"Build Time (Warm Cache): {t_cache:.2f} ms")
        print(f"Symbols Extracted: {len(compact_ctx.selected_symbols)}")
        print(f"Estimated RepoMap Tokens: {compact_ctx.estimated_tokens}")
        print(f"Cache Hits/Misses: {engine.cache.hits}/{engine.cache.misses}")
        print(f"Truncated: {compact_ctx.truncated} (Scan Truncated: {compact_ctx.scan_truncated})")

    def test_router_integration_with_context_engine(self):
        ws_dir = setup_e2e_workspace()
        engine = ContextEngine()

        mock_model = MagicMock()
        mock_model.complete.side_effect = [
            # Turn 1: Model receives pre-conditioned system prompt (with RepoMap) and decides tool call read_files
            ModelResponse(text="", tool_calls=[ToolCall(id="c1", name="read_files", arguments={"paths": ["auth.py"]})]),
            # Turn 2: Model receives real file content and answers
            ModelResponse(text="Definicion confirmada: authenticate(self, user: str, token: str) -> bool", tool_calls=[]),
        ]

        policy = Policy(ws_dir, capabilities=frozenset({Capability.READ_FILES}))
        registry = ToolRegistry()
        registry.register(Tool("read_files", "Read workspace files.", READ_FILES, Capability.READ_FILES, lambda paths: read_files(ws_dir, paths)))

        dispatcher = ToolDispatcher(registry, policy, ApprovalManager(lambda _: True), AuditLog(ws_dir / "audit.jsonl"))
        loop = AgentLoop(mock_model, dispatcher, str(ws_dir), max_iterations=4)

        planner = QwenPlanner(mock_model, ws_dir)
        validator = PlanValidator()
        verification_engine = VerificationEngine()
        orchestrator = PlanDrivenOrchestrator(planner, loop, verification_engine, validator, ws_dir)

        router = ExecutionRouter(loop, orchestrator, context_engine=engine)

        from ada.agent.state import AgentState
        state = AgentState(session_id="mock_e2e_session")

        mode, output, success, status = router.route_and_execute("hola", state)

        self.assertEqual(mode, "direct_agent")
        self.assertTrue(success)
        self.assertEqual(status, "completed")
        self.assertIn("authenticate", output)

        # Verify RepoMap was injected into system prompt
        sys_msg = state.messages[0]["content"]
        self.assertIn("=== PROJECT REPO MAP ===", sys_msg)
        self.assertIn("auth.py", sys_msg)
        self.assertIn("class Authenticator", sys_msg)

    @unittest.skipUnless(ollama_enabled(), "Set ADA_RUN_OLLAMA_INTEGRATION=1 to run live Ollama E2E test")
    def test_live_ollama_qwen3_execution(self):
        ws_dir = setup_e2e_workspace()
        engine = ContextEngine()

        provider = OllamaProvider("qwen3:8b", base_url="http://localhost:11434/v1", timeout=90.0)
        policy = Policy(ws_dir, capabilities=frozenset({Capability.READ_FILES, Capability.WRITE_FILES}))
        registry = ToolRegistry()

        registry.register(Tool("read_files", "Read workspace files.", READ_FILES, Capability.READ_FILES, lambda paths: read_files(ws_dir, paths)))
        registry.register(Tool("apply_patch", "Apply a controlled patch.", APPLY_PATCH, Capability.WRITE_FILES, lambda path, content, expected_old=None: apply_patch(ws_dir, path, content, expected_old)))

        dispatcher = ToolDispatcher(registry, policy, ApprovalManager(lambda _: True), AuditLog(ws_dir / "audit.jsonl"))
        loop = AgentLoop(provider, dispatcher, str(ws_dir), max_iterations=4)

        planner = QwenPlanner(provider, ws_dir)
        validator = PlanValidator()
        verification_engine = VerificationEngine()
        orchestrator = PlanDrivenOrchestrator(planner, loop, verification_engine, validator, ws_dir)

        router = ExecutionRouter(loop, orchestrator, context_engine=engine)

        from ada.agent.state import AgentState
        state = AgentState(session_id="live_e2e_session")

        mode, output, success, status = router.route_and_execute("hola", state)
        self.assertTrue(success)
        self.assertTrue(bool(output))


if __name__ == "__main__":
    unittest.main()
