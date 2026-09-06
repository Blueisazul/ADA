"""
Structural Security Test for ADA Transport & Auth Security Layers (Phase 12.3 / 12.5)
Verifies that ada/transport and ada/security/auth/authz contain NO direct execution calls to subprocess, shell, SandboxManager, Job Object, or Core primitives.
"""

import unittest
import inspect
import ast
import os
import re

class TestTransportStructuralSecurity(unittest.TestCase):
    def test_transport_layer_no_direct_execution_primitives(self):
        target_dirs = [
            r"C:\AI-Agent\ada\transport",
            r"C:\AI-Agent\ada\security",
        ]
        forbidden_patterns = [
            r"\bsubprocess\b",
            r"\bos\.system\b",
            r"\bshell\s*=\s*True\b",
            r"\bCreateProcess\b",
            r"\beval\s*\(",
            r"\bexec\s*\(",
            r"\bSandboxManager\b",
            r"\bWin32JobManager\b",
            r"\bAppContainerSandbox\b",
            r"\bCommandSpec\b",
            r"\bGitTool\b",
            r"\bProjectOrchestrator\b",
            r"\bTaskExecutor\b",
            r"\bPlanner\b",
        ]

        for target_dir in target_dirs:
            for root, _, files in os.walk(target_dir):
                for f in files:
                    # Exclude security policies that intentionally validate git/command policy strings
                    if f.endswith(".py") and f not in ("git_policy.py", "command_policy.py", "capabilities.py"):
                        filepath = os.path.join(root, f)
                        with open(filepath, "r", encoding="utf-8") as file:
                            content = file.read()
                        
                        for pattern in forbidden_patterns:
                            match = re.search(pattern, content)
                            self.assertIsNone(
                                match,
                                f"Forbidden execution/core symbol '{pattern}' found in module {f}!"
                            )

if __name__ == "__main__":
    unittest.main()
