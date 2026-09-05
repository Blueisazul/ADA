import tempfile
import unittest
from pathlib import Path

from ada.security.capabilities import Capability
from ada.security.git_policy import GitPolicyError
from ada.security.permissions import Policy
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.execution.git import git
from ada.tools.registry import ToolRegistry
from ada.tools.dispatcher import ToolDispatcher


class DispatcherBoundaryTests(unittest.TestCase):
    def test_arbitrary_git_helper_is_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(GitPolicyError):
                git(root, Policy(root, capabilities=frozenset({Capability.USE_GIT})), "git status")

    def test_unknown_tool_is_audited_before_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audit = AuditLog(root / "audit.jsonl")
            dispatcher = ToolDispatcher(ToolRegistry(), Policy(root), ApprovalManager(), audit)
            with self.assertRaises(ValueError):
                dispatcher.dispatch("missing", {})
            self.assertIn("unknown tool", (root / "audit.jsonl").read_text(encoding="utf-8"))