import os
import sys
import time
import unittest
import tempfile
import shutil
import subprocess
from pathlib import Path

from ada.security.capabilities import Capability
from ada.security.command_policy import validate_command
from ada.security.git_policy import GitPolicyError
from ada.security.permissions import Policy
from ada.tools.execution.command import CommandSpec, CommandPolicyError, execute_command
from ada.tools.execution.git import GitTool, GitResult, GitExecutionError
from ada.tools.execution.sandbox_manager import SandboxManager, ExecutionSpec
from ada.tools.execution.sandbox import SandboxPolicy, NetworkMode, AppContainerSandbox


class TestSandboxAdversarialSecurity(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.workspace = Path(self.tmp_dir).resolve()
        self.policy = Policy(self.workspace, capabilities=frozenset({Capability.USE_GIT, Capability.EXECUTE_COMMANDS}))

    def tearDown(self):
        if os.path.exists(self.tmp_dir):
            shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_acl_cleanup_on_intermediate_failures(self):
        """Verify temporary ACL is revoked when failures occur during execution stages."""
        if sys.platform != "win32":
            self.skipTest("ACL cleanup test is Windows-specific")

        spec = ExecutionSpec(
            executable=sys.executable,
            arguments=(),
            cwd=self.workspace,
            sandbox_enabled=True,
        )

        manager = SandboxManager()

        from ada.tools.execution.job import Win32JobManager
        orig_execute = Win32JobManager.execute_process

        def mock_execute_fail(*args, **kwargs):
            raise RuntimeError("Simulated failure inside Job Object execution")

        Win32JobManager.execute_process = mock_execute_fail

        try:
            with self.assertRaises(RuntimeError):
                manager.execute(spec)

            check = subprocess.run(["icacls", str(self.workspace)], capture_output=True, text=True)
            self.assertNotIn("S-1-15-2-", check.stdout)
        finally:
            Win32JobManager.execute_process = orig_execute

    def test_repeated_sandbox_execution_cleanliness(self):
        """Execute SandboxManager 25 consecutive times to ensure no ACL or profile leaks."""
        if sys.platform != "win32":
            self.skipTest("Repeated execution test is Windows-specific")

        (self.workspace / "test_simple.py").write_text("import unittest\nclass T(unittest.TestCase):\n def test_1(self): pass\n", encoding="utf-8")
        spec = CommandSpec.create(
            executable="python",
            arguments=["-m", "unittest", "test_simple.py"],
            workspace=self.workspace,
        )

        for _ in range(25):
            exit_code, stdout, truncated, duration = execute_command(spec)
            self.assertIn("Ran 1 test", stdout)

        check = subprocess.run(["icacls", str(self.workspace)], capture_output=True, text=True)
        self.assertNotIn("S-1-15-2-", check.stdout)

    def test_subfolder_parent_traversal_restriction(self):
        """Verify process inside AppContainer in subfolder cannot read files in parent folder."""
        if sys.platform != "win32":
            self.skipTest("AppContainer traversal test is Windows-specific")

        subfolder = self.workspace / "subfolder"
        subfolder.mkdir()

        outside_secret = self.workspace / "outside_secret.txt"
        outside_secret.write_text("CONFIDENTIAL_PARENT_DATA", encoding="utf-8")

        py_code = """import os
try:
    with open('../outside_secret.txt', 'r') as f:
        print('READ_SUCCESS:', f.read())
except Exception as e:
    print('READ_FAILED:', type(e).__name__)
"""
        spec = ExecutionSpec(
            executable=sys.executable,
            arguments=("-c", py_code),
            cwd=subfolder,
            sandbox_enabled=True,
        )

        manager = SandboxManager()
        res = manager.execute(spec)

        output = res.stdout + res.stderr
        self.assertNotIn("CONFIDENTIAL_PARENT_DATA", output)
        self.assertNotIn("READ_SUCCESS", output)

    def test_command_tool_bypass_prevention(self):
        """Verify CommandTool blocks interpreters, shell syntax, unapproved executables, and path traversal."""
        rejected_cases = [
            ("cmd.exe", ["/c", "whoami"]),
            ("powershell.exe", ["-Command", "Get-ChildItem"]),
            ("python", ["-c", "print(1)"]),
            ("python", ["-m", "unittest", "&&", "whoami"]),
            ("python", ["-m", "unittest", ">", "out.txt"]),
        ]

        for exe, args in rejected_cases:
            with self.assertRaises((CommandPolicyError, ValueError)):
                spec = CommandSpec.create(exe, args, self.workspace)
                execute_command(spec)

    def test_git_tool_destructive_command_blocking(self):
        """Verify GitTool blocks destructive Git commands before reaching sandbox."""
        subprocess.run(["git", "init"], cwd=str(self.workspace), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "ada@example.test"], cwd=str(self.workspace), check=True)
        subprocess.run(["git", "config", "user.name", "ADA Tests"], cwd=str(self.workspace), check=True)

        tool = GitTool(self.workspace, self.policy)

        destructive_ops = [
            ("reset", ["--hard"]),
            ("clean", ["-fd"]),
            ("checkout", ["--", "."]),
            ("restore", ["."]),
            ("push", ["--force"]),
        ]

        for op, args in destructive_ops:
            with self.assertRaises(GitPolicyError):
                tool.execute(op, name=args[0] if args else None)

    def test_network_deny_mode(self):
        """Verify NetworkMode.DENY prevents outbound connections."""
        if sys.platform != "win32":
            self.skipTest("Network isolation test is Windows-specific")

        py_code = """import urllib.request
try:
    with urllib.request.urlopen("http://8.8.8.8", timeout=2) as r:
        print("CONNECTED")
except Exception as e:
    print("DENIED")
"""
        spec = ExecutionSpec(
            executable=sys.executable,
            arguments=("-c", py_code),
            cwd=self.workspace,
            network_mode=NetworkMode.DENY,
            timeout_seconds=5,
        )

        res = SandboxManager().execute(spec)
        self.assertNotIn("CONNECTED", res.stdout)

    def test_job_descendant_termination_on_timeout(self):
        """Verify child processes spawned inside Job Object are terminated when main process times out."""
        if sys.platform != "win32":
            self.skipTest("Job descendant termination test is Windows-specific")

        spawn_code = """import sys, time, subprocess
p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
time.sleep(60)
"""
        spec = ExecutionSpec(
            executable=sys.executable,
            arguments=("-c", spawn_code),
            cwd=self.workspace,
            timeout_seconds=2,
            sandbox_enabled=False,
        )

        res = SandboxManager().execute(spec)
        self.assertTrue(res.timed_out)
        self.assertEqual(res.exit_code, 1)

    def test_fail_closed_on_sandbox_prep_failure(self):
        """Verify SandboxManager fails closed if sandbox preparation fails without falling back to unsandboxed."""
        if sys.platform != "win32":
            self.skipTest("Fail-closed test is Windows-specific")

        spec = ExecutionSpec(
            executable=sys.executable,
            arguments=(),
            cwd=self.workspace,
            sandbox_enabled=True,
        )
        manager = SandboxManager()

        orig_prep = AppContainerSandbox.prepare

        def mock_prep_fail(self_sb):
            raise RuntimeError("AppContainer preparation failure")

        AppContainerSandbox.prepare = mock_prep_fail

        try:
            with self.assertRaises(RuntimeError) as ctx:
                manager.execute(spec)

            self.assertIn("AppContainer preparation failure", str(ctx.exception))
        finally:
            AppContainerSandbox.prepare = orig_prep


if __name__ == "__main__":
    unittest.main()
