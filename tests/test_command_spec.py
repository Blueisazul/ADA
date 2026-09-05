import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ada.tools.execution.command import CommandPolicyError, CommandSpec, ResourceLimits, build_child_environment, execute_command
from ada.tools.execution.tests import run_tests


class CommandSpecTests(unittest.TestCase):
    def test_arguments_are_structured_and_literal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            spec = CommandSpec.create("python", ["-m", "unittest", "discover", "-s", "."], root)
            self.assertEqual(spec.executable, "python")
            self.assertEqual(spec.arguments[1], "unittest")
            self.assertEqual(spec.network_mode, "deny")

    def test_shell_syntax_and_interpreters_are_rejected_without_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rejected = [
                ("cmd.exe", ("/c", "echo hi")),
                ("powershell.exe", ("-Command", "Get-ChildItem")),
                ("python", ("-c", "print(1)")),
                ("python", ("-m", "unittest", "&&", "whoami")),
                ("python", ("-m", "unittest", ">", "out.txt")),
            ]
            for executable, arguments in rejected:
                with self.assertRaises(CommandPolicyError):
                    execute_command(CommandSpec.create(executable, arguments, root))

    def test_environment_is_reduced_and_secrets_are_not_inherited(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.dict(os.environ, {"PYTHONPATH": "evil", "ADA_API_KEY": "fake-secret", "HTTP_PROXY": "http://proxy"}, clear=False):
                environment = build_child_environment(CommandSpec.create("python", (), root, network_mode="deny"))
            self.assertEqual(environment["PYTHONPATH"], "")
            self.assertNotIn("ADA_API_KEY", environment)
            self.assertNotIn("HTTP_PROXY", environment)

    def test_absolute_path_outside_workspace_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside:
            with self.assertRaises(CommandPolicyError):
                execute_command(CommandSpec.create("python", ("-m", "unittest", "-s", outside), Path(directory)))

    def test_tests_executor_uses_structured_python(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "test_ok.py").write_text("import unittest\nclass T(unittest.TestCase):\n def test_ok(self): self.assertTrue(True)\n", encoding="utf-8")
            result = run_tests(root)
            self.assertIn("exit_code=0", str(result))
