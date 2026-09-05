import tempfile
import unittest
from pathlib import Path

from ada.agent.loop import AgentLoop
from ada.models.base import ModelResponse, ToolCall
from ada.security.capabilities import Capability
from ada.security.permissions import Policy
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.base import Tool
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.execution.shell import shell
from ada.tools.filesystem.list import list_files
from ada.tools.filesystem.patch import apply_patch
from ada.tools.registry import ToolRegistry
from ada.tools.schemas import APPLY_PATCH, LIST_FILES, SHELL


class ControlledTaskModel:
    model = "functional-test"

    def __init__(self):
        self.step = 0

    def complete(self, messages, tools):
        self.step += 1
        calls = {
            1: ToolCall("1", "list_files", {}),
            2: ToolCall("2", "apply_patch", {"path": "app.py", "content": "print('updated')\n", "expected_old": "print('initial')\n"}),
            3: ToolCall("3", "shell", {"executable": "python", "arguments": ["-m", "unittest", "discover", "-s", "tests"]}),
        }
        if self.step in calls:
            return ModelResponse(text="Voy a ejecutar el siguiente paso.", tool_calls=(calls[self.step],))
        return ModelResponse(text="Inspeccioné los archivos, apliqué el cambio controlado y ejecuté los tests correctamente.")


class FunctionalTaskTests(unittest.TestCase):
    def test_inspect_modify_test_and_summarize(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "tests").mkdir()
            (root / "app.py").write_text("print('initial')\n", encoding="utf-8")
            (root / "tests/test_smoke.py").write_text("import unittest\nclass Smoke(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n", encoding="utf-8")
            policy = Policy(root, capabilities=frozenset({Capability.READ_FILES, Capability.WRITE_FILES, Capability.EXECUTE_COMMANDS}))
            registry = ToolRegistry()
            registry.register(Tool("list_files", "list", LIST_FILES, Capability.READ_FILES, lambda path="": list_files(root, path)))
            registry.register(Tool("apply_patch", "patch", APPLY_PATCH, Capability.WRITE_FILES, lambda path, content, expected_old=None: apply_patch(root, path, content, expected_old)))
            registry.register(Tool("shell", "shell", SHELL, Capability.EXECUTE_COMMANDS, lambda executable, arguments: shell(root, policy, executable, arguments, timeout=20)))
            dispatcher = ToolDispatcher(registry, policy, ApprovalManager(lambda _: True), AuditLog(root / "audit.jsonl"))
            loop = AgentLoop(ControlledTaskModel(), dispatcher, str(root), max_iterations=6)
            result = loop.run("Inspecciona, corrige y prueba este proyecto.")
            self.assertIn("correctamente", result)
            self.assertIn("updated", (root / "app.py").read_text(encoding="utf-8"))
            self.assertEqual(len((root / "audit.jsonl").read_text(encoding="utf-8").splitlines()), 3)