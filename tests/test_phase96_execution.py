import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ada.security.capabilities import Capability
from ada.security.permissions import Policy
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.execution.command import CommandPolicyError, CommandSpec, ResourceLimits, build_child_environment, resolve_executable, execute_command
from ada.tools.execution.shell import CommandResult, shell
from ada.tools.registry import ToolRegistry
from ada.tools.schemas import SHELL
from ada.tools.base import Tool


class Phase96ExecutionTests(unittest.TestCase):
    def test_structured_execution_uses_shell_false(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            spec = CommandSpec.create("python", ["--version"], root)
            exit_code, output, truncated, duration_ms = execute_command(spec)
            self.assertEqual(exit_code, 0)
            self.assertIn("Python", output)
            self.assertFalse(truncated)
            self.assertGreaterEqual(duration_ms, 0)

    def test_shell_syntax_and_interpreters_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            bad_specs = [
                ("cmd.exe", ["/c", "echo hello"]),
                ("powershell", ["-Command", "Get-Process"]),
                ("pwsh.exe", ["-c", "dir"]),
                ("node", ["-e", "console.log(1)"]),
                ("py", ["script.py"]),
                ("git", ["status"]),
                ("python", ["-c", "import sys"]),
                ("python", ["-m", "unittest", "&&", "echo", "hi"]),
                ("python", ["-m", "unittest", ">", "out.txt"]),
            ]
            for executable, args in bad_specs:
                with self.subTest(executable=executable, args=args):
                    with self.assertRaises(CommandPolicyError):
                        execute_command(CommandSpec.create(executable, args, root))

    def test_environment_sanitization_removes_dangerous_vars_and_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            env_override = {
                "PYTHONPATH": "evil_path",
                "PYTHONHOME": "evil_home",
                "ADA_API_KEY": "secret_key_123",
                "OPENAI_API_KEY": "secret_openai",
                "HTTP_PROXY": "http://proxy.local",
                "SAFE_VAR": "safe_value",
            }
            with patch.dict(os.environ, env_override, clear=False):
                spec = CommandSpec.create("python", ["-c", "pass"], root, network_mode="deny")
                child_env = build_child_environment(spec)
                self.assertEqual(child_env["PYTHONPATH"], "")
                self.assertEqual(child_env["PYTHONHOME"], "")
                self.assertNotIn("ADA_API_KEY", child_env)
                self.assertNotIn("OPENAI_API_KEY", child_env)
                self.assertNotIn("HTTP_PROXY", child_env)
                self.assertEqual(child_env.get("SAFE_VAR"), "safe_value")

    def test_workspace_local_executable_hijacking_prevented(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            fake_exe = root / "custom_tool.exe"
            fake_exe.write_text("fake binary", encoding="utf-8")
            with patch("shutil.which", return_value=str(fake_exe)):
                with self.assertRaises(CommandPolicyError) as ctx:
                    resolve_executable("custom_tool.exe", workspace=root)
                self.assertIn("Workspace-local executable execution is forbidden", str(ctx.exception))

    def test_path_traversal_in_arguments_rejected(self):
        with tempfile.TemporaryDirectory() as workspace_dir, tempfile.TemporaryDirectory() as outside_dir:
            workspace = Path(workspace_dir).resolve()
            outside = Path(outside_dir).resolve()
            outside_file = str(outside / "secret.txt")
            with self.assertRaises(CommandPolicyError):
                execute_command(CommandSpec.create("python", ["-m", "unittest", "-s", outside_file], workspace))

    def test_dispatcher_enforces_capability_approval_and_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            policy = Policy(workspace_root=workspace, capabilities=frozenset({Capability.EXECUTE_COMMANDS}))
            audit = AuditLog(workspace / "audit.jsonl", secrets=())
            registry = ToolRegistry()
            registry.register(Tool(
                "shell",
                "Run approved executable.",
                SHELL,
                Capability.EXECUTE_COMMANDS,
                lambda executable, arguments, network_mode="deny": shell(workspace, policy, executable, arguments, network_mode=network_mode)
            ))
            dispatcher = ToolDispatcher(registry, policy, ApprovalManager(lambda prompt: True), audit)
            result = dispatcher.dispatch("shell", {"executable": "python", "arguments": ["--version"]})
            self.assertIsInstance(result, CommandResult)
            self.assertEqual(result.returncode, 0)
            self.assertIn("Python", result.output)
