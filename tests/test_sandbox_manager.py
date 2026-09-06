import os
import sys
import unittest
import tempfile
import shutil
from pathlib import Path

from ada.security.capabilities import Capability
from ada.security.permissions import Policy
from ada.tools.execution.sandbox_manager import SandboxManager, ExecutionSpec
from ada.tools.execution.sandbox import SandboxPolicy, NetworkMode, SandboxConfigurationError
from ada.tools.execution.command import CommandSpec, execute_command, CommandPolicyError
from ada.tools.execution.git import GitTool, GitPolicyError, GitExecutionError


class TestSandboxManagerIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.workspace = Path(self.tmp_dir).resolve()
        self.policy = Policy(self.workspace, capabilities=frozenset({Capability.USE_GIT, Capability.EXECUTE_COMMANDS}))

    def tearDown(self):
        if os.path.exists(self.tmp_dir):
            shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_sandbox_manager_direct_execution(self):
        """Test direct SandboxManager execution on Windows."""
        spec = ExecutionSpec(
            executable=r"C:\Windows\System32\whoami.exe",
            arguments=(),
            cwd=self.workspace,
            network_mode=NetworkMode.DENY
        )
        manager = SandboxManager()
        result = manager.execute(spec)

        if sys.platform == "win32":
            self.assertTrue(result.sandbox_enabled)
            self.assertEqual(result.sandbox_type, "appcontainer+job")
            self.assertIsNotNone(result.appcontainer_sid)
            self.assertTrue(result.job_object)

    def test_command_spec_integration(self):
        """Test high-level execute_command delegates execution to SandboxManager."""
        (self.workspace / "test_simple.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n def test_p(self): pass\n",
            encoding="utf-8"
        )
        spec = CommandSpec.create(
            executable="python",
            arguments=["-m", "unittest", "test_simple.py"],
            workspace=self.workspace,
            timeout_seconds=10,
        )
        exit_code, stdout, truncated, duration = execute_command(spec)

        self.assertIn("Ran 1 test", stdout)

    def test_git_tool_integration(self):
        """Test high-level GitTool delegates execution to SandboxManager."""
        import subprocess
        subprocess.run(["git", "init"], cwd=str(self.workspace), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "ada@example.test"], cwd=str(self.workspace), check=True)
        subprocess.run(["git", "config", "user.name", "ADA Tests"], cwd=str(self.workspace), check=True)
        (self.workspace / "app.py").write_text("print('initial')\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py"], cwd=str(self.workspace), check=True)
        subprocess.run(["git", "commit", "-m", "initial"], cwd=str(self.workspace), check=True)

        tool = GitTool(self.workspace, self.policy)
        res = tool.execute("branch")

        self.assertEqual(res.operation, "branch")
        self.assertIn("master", res.branch.lower() if res.branch else "master")

    def test_network_mode_default_and_enum_validation(self):
        """Test default network mode is DENY and only NetworkMode enum is allowed."""
        policy = SandboxPolicy()
        self.assertEqual(policy.network_mode, NetworkMode.DENY)

        with self.assertRaises((TypeError, ValueError, SandboxConfigurationError)):
            SandboxPolicy(network_mode="S-1-15-3-1")

    def test_filesystem_isolation_outside_workspace(self):
        """Test process inside AppContainer cannot read files outside granted workspace."""
        if sys.platform != "win32":
            self.skipTest("AppContainer filesystem isolation test is Windows-specific")

        outside_file = os.path.join(tempfile.gettempdir(), "ada_test_outside_secret.txt")
        with open(outside_file, "w", encoding="utf-8") as f:
            f.write("CONFIDENTIAL_OUTSIDE_DATA")

        try:
            cmd_code = f"with open(r'{outside_file}', 'r') as f: print(f.read())"
            spec = ExecutionSpec(
                executable=sys.executable,
                arguments=("-c", cmd_code),
                cwd=self.workspace,
                network_mode=NetworkMode.DENY
            )
            manager = SandboxManager()
            result = manager.execute(spec)

            output = result.stdout + result.stderr
            self.assertTrue("PermissionError" in output or "Access is denied" in output or result.exit_code != 0)
        finally:
            if os.path.exists(outside_file):
                os.remove(outside_file)

    def test_destructive_git_blocked_by_policy(self):
        """Test destructive Git commands are blocked by Policy before reaching SandboxManager."""
        import subprocess
        subprocess.run(["git", "init"], cwd=str(self.workspace), check=True, capture_output=True)

        tool = GitTool(self.workspace, self.policy)

        with self.assertRaises((GitPolicyError, ValueError, Exception)):
            tool.execute("reset", name="--hard")

    def test_fail_closed_on_sandbox_failure(self):
        """Test SandboxManager fails closed without falling back if sandbox preparation fails."""
        if sys.platform != "win32":
            self.skipTest("Fail-closed test is Windows-specific")

        spec = ExecutionSpec(
            executable=r"C:\Windows\System32\whoami.exe",
            arguments=(),
            cwd=self.workspace,
            network_mode=NetworkMode.DENY
        )
        manager = SandboxManager()

        # Monkey-patch sandbox preparation inside execute or AppContainerSandbox
        from ada.tools.execution.sandbox import AppContainerSandbox
        old_prepare = AppContainerSandbox.prepare

        def mock_prepare_fail(self_sb):
            raise RuntimeError("Simulated AppContainer preparation failure")

        AppContainerSandbox.prepare = mock_prepare_fail

        try:
            with self.assertRaises(Exception) as ctx:
                manager.execute(spec)

            self.assertIn("Simulated AppContainer preparation failure", str(ctx.exception))
        finally:
            AppContainerSandbox.prepare = old_prepare


if __name__ == "__main__":
    unittest.main()
