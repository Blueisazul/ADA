"""
AST Structural Security Tests for ADA CLI (Phase 12.7)
Ensures ADA CLI does NOT import or call execution primitives, subprocess, shell, or Win32 APIs directly.
CLI must act exclusively as a Service Consumer via Transport Client.
"""

import unittest
import ast
import os


class TestCLISecurityBoundary(unittest.TestCase):

    def setUp(self):
        self.cli_path = r"C:\AI-Agent\ada\interface\cli.py"
        self.assertTrue(os.path.exists(self.cli_path), "cli.py file must exist")
        with open(self.cli_path, "r", encoding="utf-8") as f:
            self.code = f.read()
        self.tree = ast.parse(self.code, filename="cli.py")

    def test_no_forbidden_module_imports(self):
        forbidden_imports = {
            "subprocess", "os.system", "os.kill", "os.killpg",
            "ctypes", "win32process", "win32api", "win32job",
            "ada.tools.execution.command", "ada.tools.execution.job",
            "ada.tools.execution.sandbox", "ada.tools.execution.sandbox_manager",
            "ada.executor", "ada.orchestrator", "ada.planner", "ada.verification"
        }

        imported_modules = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_modules.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported_modules.add(node.module)

        for forbidden in forbidden_imports:
            self.assertNotIn(
                forbidden, imported_modules,
                f"CLI module violation: '{forbidden}' must NOT be imported in cli.py"
            )

    def test_no_forbidden_function_calls(self):
        forbidden_calls = {
            "system", "popen", "kill", "terminate", "TerminateProcess", "TerminateJobObject",
            "CreateProcess", "taskkill", "eval", "exec"
        }

        call_names = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    call_names.add(node.func.id)
                elif isinstance(node.func, ast.Attribute):
                    call_names.add(node.func.attr)

        for forbidden in forbidden_calls:
            self.assertNotIn(
                forbidden, call_names,
                f"CLI AST security violation: direct call to '{forbidden}' is strictly forbidden in cli.py"
            )


if __name__ == "__main__":
    unittest.main()
