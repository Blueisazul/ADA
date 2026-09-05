import os
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ada.agent.loop import AgentLoop
from ada.models.ollama import OllamaProvider
from ada.security.capabilities import Capability
from ada.security.permissions import Policy
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.base import Tool
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.execution.shell import shell
from ada.tools.filesystem.list import list_files
from ada.tools.filesystem.patch import apply_patch
from ada.tools.filesystem.read import read_files
from ada.tools.registry import ToolRegistry
from ada.tools.schemas import APPLY_PATCH, LIST_FILES, READ_FILES, SHELL


def ollama_enabled() -> bool:
    return os.getenv("ADA_RUN_OLLAMA_INTEGRATION") == "1"


def build_real_loop(root: Path) -> AgentLoop:
    provider = OllamaProvider(
        os.getenv("ADA_OLLAMA_MODEL", "qwen3:8b"),
        base_url=os.getenv("ADA_OLLAMA_BASE_URL", "http://localhost:11434/v1"),
        timeout=float(os.getenv("ADA_MODEL_TIMEOUT", "90")),
    )
    provider.check_connection()
    policy = Policy(root, capabilities=frozenset({Capability.READ_FILES, Capability.WRITE_FILES, Capability.EXECUTE_COMMANDS}))
    registry = ToolRegistry()
    read_state = {"completed": False}

    def read_workspace(paths):
        result = read_files(root, paths)
        read_state["completed"] = True
        return result

    def patch_workspace(path, content, expected_old=None):
        if not read_state["completed"]:
            raise PermissionError("Integration workspace requires read_files before apply_patch")
        return apply_patch(root, path, content, expected_old)

    registry.register(Tool("read_files", "Read workspace files.", READ_FILES, Capability.READ_FILES, read_workspace))
    registry.register(Tool("list_files", "List workspace files.", LIST_FILES, Capability.READ_FILES, lambda path="": list_files(root, path)))
    registry.register(Tool("apply_patch", "Apply a controlled patch.", APPLY_PATCH, Capability.WRITE_FILES, patch_workspace))
    registry.register(Tool("shell", "Run a workspace test command.", SHELL, Capability.EXECUTE_COMMANDS, lambda executable, arguments: shell(root, policy, executable, arguments, timeout=30)))
    dispatcher = ToolDispatcher(registry, policy, ApprovalManager(lambda _: True), AuditLog(root / "audit.jsonl"))
    return AgentLoop(provider, dispatcher, str(root), max_iterations=6, max_errors=2)


@unittest.skipUnless(ollama_enabled(), "Set ADA_RUN_OLLAMA_INTEGRATION=1 to run Ollama integration tests")
class OllamaIntegrationTests(unittest.TestCase):
    def test_real_agent_inspects_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "README.md").write_text("ADA workspace\n", encoding="utf-8")
            result = build_real_loop(root).run("Inspecciona el workspace y dime qué archivos importantes contiene. Usa list_files.")
            self.assertTrue(result.strip())
            audit = [json.loads(line) for line in (root / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertIn("list_files", {entry["tool"] for entry in audit})

    def test_real_agent_repairs_isolated_fixture(self):
        fixture = Path(__file__).parents[1] / "fixtures" / "agent_workspace"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "agent_workspace"
            shutil.copytree(fixture, root)
            before = subprocess.run(
                ["python", "-m", "unittest", "discover", "-s", ".", "-p", "test_*.py"],
                cwd=root,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(before.returncode, 0, before.stdout + before.stderr)

            approvals: list[str] = []

            def approve(prompt: str) -> bool:
                approvals.append(prompt)
                return True

            loop = build_real_loop(root)
            loop.dispatcher.approvals = ApprovalManager(approve)
            result = loop.run(
                "Analiza este proyecto y corrige el fallo de is_even. "
                "Sigue exactamente esta secuencia usando herramientas: primero llama shell "
                "con executable `python` y arguments [`-m`, `unittest`, `discover`, `-s`, `.`, `-p`, `test_*.py`]; después llama "
                "read_files con paths [\"app.py\", \"test_app.py\"] (usa rutas relativas, nunca rutas absolutas); "
                "después llama apply_patch sobre app.py para cambiar `return value % 2 == 1` por "
                "`return value % 2 == 0`; finalmente llama shell otra vez con los mismos argumentos de tests. "
                "Explica qué encontraste, qué archivo modificaste y el resultado antes y después."
            )

            after = subprocess.run(
                ["python", "-m", "unittest", "discover", "-s", ".", "-p", "test_*.py"],
                cwd=root,
                capture_output=True,
                text=True,
            )
            audit_text = (root / "audit.jsonl").read_text(encoding="utf-8") if (root / "audit.jsonl").exists() else "<no audit>"
            self.assertEqual(after.returncode, 0, f"{after.stdout}{after.stderr}\nADA result: {result}\nApprovals: {approvals}\nAudit: {audit_text}")
            self.assertIn("value % 2 == 0", (root / "app.py").read_text(encoding="utf-8"))
            self.assertTrue(approvals)
            self.assertTrue(result.strip())

            audit = [json.loads(line) for line in (root / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
            tools = {entry["tool"] for entry in audit}
            self.assertTrue({"read_files", "apply_patch", "shell"}.issubset(tools), audit)
            self.assertTrue(all(entry["approved"] for entry in audit if entry["tool"] in {"apply_patch", "shell"}))
            self.assertNotIn("api_key", (root / "audit.jsonl").read_text(encoding="utf-8").lower())

