import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from ada.security.capabilities import Capability
from ada.security.command_policy import validate_command
from ada.security.git_policy import GitPolicyError, validate_git_command
from ada.security.permissions import Policy
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.base import Tool
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.execution.git import GitExecutionError, GitTool
from ada.tools.execution.shell import shell
from ada.tools.registry import ToolRegistry
from ada.tools.schemas import GIT


def run_git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True)


class GitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        run_git(self.root, "init")
        run_git(self.root, "config", "user.email", "ada@example.test")
        run_git(self.root, "config", "user.name", "ADA Tests")
        (self.root / "app.py").write_text("print('initial')\n", encoding="utf-8")
        run_git(self.root, "add", "app.py")
        run_git(self.root, "commit", "-m", "initial")
        self.policy = Policy(self.root, capabilities=frozenset({Capability.USE_GIT, Capability.EXECUTE_COMMANDS}))
        self.git = GitTool(self.root, self.policy, timeout=10, max_output_chars=500)

    def tearDown(self):
        self.temp.cleanup()

    def test_read_operations_and_limited_log(self):
        (self.root / "app.py").write_text("print('changed')\n", encoding="utf-8")
        self.assertIn("app.py", self.git.execute("status").output)
        self.assertIn("changed", self.git.execute("diff").output)
        self.assertTrue(self.git.execute("diff_stat").output)
        self.assertTrue(self.git.execute("branch").branch)
        self.assertLessEqual(len(self.git.execute("log", limit=1).output.splitlines()), 1)

    def test_create_branch_without_checkout(self):
        current = self.git.execute("branch").branch
        result = self.git.execute("create_branch", name="ada/work")
        self.assertEqual(result.branch, current)
        branches = run_git(self.root, "branch", "--list", "ada/work").stdout
        self.assertIn("ada/work", branches)
        self.assertEqual(self.git.execute("branch").branch, current)

    def test_non_git_workspace_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            policy = Policy(root, capabilities=frozenset({Capability.USE_GIT}))
            with self.assertRaises(GitExecutionError):
                GitTool(root, policy).execute("status")

    def test_sensitive_diff_is_not_returned(self):
        (self.root / ".env").write_text("API_KEY=secret-value\n", encoding="utf-8")
        result = self.git.execute("status")
        self.assertTrue(result.sensitive_content)
        self.assertNotIn("secret-value", result.output)

    def test_output_limit_and_audit(self):
        (self.root / "app.py").write_text("x\n" * 1000, encoding="utf-8")
        result = self.git.execute("diff")
        self.assertLessEqual(len(result.output), 520)
        registry = ToolRegistry()
        registry.register(Tool("git", "git", GIT, Capability.USE_GIT, self.git.execute))
        audit_path = self.root / "audit.jsonl"
        dispatcher = ToolDispatcher(registry, self.policy, ApprovalManager(), AuditLog(audit_path))
        dispatcher.dispatch("git", {"operation": "status"})
        entry = json.loads(audit_path.read_text(encoding="utf-8"))
        self.assertEqual(entry["operation"], "status")
        self.assertIn("duration_ms", entry)
        self.assertNotIn("secret-value", audit_path.read_text(encoding="utf-8"))

    def test_dangerous_commands_and_shell_bypass_are_rejected(self):
        dangerous = [
            "git reset --hard HEAD",
            "git clean -fd",
            "git clean -fdx",
            "git checkout -- .",
            "git restore .",
            "git branch -D old",
            "git push --force origin main",
            "git push --force-with-lease origin main",
        ]
        for command in dangerous:
            with self.assertRaises(GitPolicyError):
                validate_git_command(command)
            with self.assertRaises(PermissionError):
                shell(self.root, self.policy, "git", tuple(command.split()[1:]))
        with self.assertRaises(GitPolicyError):
            validate_command("git reset --hard HEAD", self.policy)

    def test_outside_workspace_repo_is_rejected(self):
        nested = self.root / "nested"
        nested.mkdir()
        with self.assertRaises(GitExecutionError):
            GitTool(nested, self.policy).execute("status")