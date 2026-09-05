import json
import tempfile
import unittest
from pathlib import Path

from ada.security.capabilities import Capability
from ada.security.permissions import Policy
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.base import Tool
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.filesystem.list import list_files
from ada.tools.filesystem.patch import apply_patch
from ada.tools.filesystem.read import read_files
from ada.tools.registry import ToolRegistry
from ada.tools.search.text import search
from ada.tools.validation import ToolInputError


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "src").mkdir()
        (self.root / "src/main.py").write_text("hello\nworld\n", encoding="utf-8")
        self.policy = Policy(self.root, capabilities=frozenset({Capability.READ_FILES, Capability.WRITE_FILES}))
        registry = ToolRegistry()
        registry.register(Tool("read", "read", {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}, Capability.READ_FILES, lambda path: read_files(self.root, [path])))
        registry.register(Tool("patch", "patch", {"type": "object"}, Capability.WRITE_FILES, lambda path, content, expected_old=None: apply_patch(self.root, path, content, expected_old)))
        self.audit_path = self.root / "audit.jsonl"
        self.dispatcher = ToolDispatcher(registry, self.policy, ApprovalManager(lambda _: True), AuditLog(self.audit_path))

    def tearDown(self):
        self.temp.cleanup()

    def test_filesystem_operations_stay_in_workspace(self):
        self.assertIn("hello", read_files(self.root, ["src/main.py"]))
        self.assertIn("src/main.py", list_files(self.root))
        self.assertTrue(search(self.root, "world"))
        with self.assertRaises(PermissionError):
            read_files(self.root, ["../outside.txt"])

    def test_dispatcher_approves_and_audits_write(self):
        self.dispatcher.dispatch("patch", {"path": "src/main.py", "content": "ADA", "expected_old": "hello"})
        self.assertIn("ADA", (self.root / "src/main.py").read_text(encoding="utf-8"))
        entry = json.loads(self.audit_path.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(entry["tool"], "patch")
        self.assertTrue(entry["approved"])

    def test_dispatcher_rejects_unknown_input_before_execution(self):
        with self.assertRaises(ToolInputError):
            self.dispatcher.dispatch("read", {"path": "src/main.py", "unexpected": True})

    def test_audit_redacts_secret_values(self):
        audit = AuditLog(self.root / "secret.jsonl", ("secret-value",))
        audit.record("shell", {"command": "--api-key secret-value"}, "secret-value", True)
        text = (self.root / "secret.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("secret-value", text)
