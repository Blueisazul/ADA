"""
ADA vNext — Security, Policy & Confinement Unit Tests
"""

import unittest
import tempfile
import os
from pathlib import Path

from ada_vnext.security.policy import (
    PathPolicy, PathTraversalError, WorkspaceViolationError,
    CommandPolicy, CommandPolicyError, SecretRedactor,
    AuthenticationProvider, AuthorizationPolicy, Action, Resource, Principal
)

class TestVNextSecurity(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.policy = PathPolicy(self.temp_dir)

    def test_workspace_confinement_pass(self):
        target = os.path.join(self.temp_dir, "subdir", "file.txt")
        resolved = self.policy.validate_path(target)
        self.assertTrue(str(resolved).startswith(str(Path(self.temp_dir).resolve())))

    def test_workspace_escape_rejected(self):
        outside = r"C:\Windows\System32"
        with self.assertRaises(WorkspaceViolationError):
            self.policy.validate_path(outside)

    def test_path_traversal_rejected(self):
        traversal = os.path.join(self.temp_dir, "..", "secret.txt")
        with self.assertRaises((PathTraversalError, WorkspaceViolationError)):
            self.policy.validate_path(traversal)

    def test_command_policy_validation(self):
        # Allowed bare executable
        CommandPolicy.validate_command("python", ["script.py"])

        # Forbidden inline interpreter code
        with self.assertRaises(CommandPolicyError):
            CommandPolicy.validate_command("python", ["-c", "import os"])

        # Forbidden destructive commands
        with self.assertRaises(CommandPolicyError):
            CommandPolicy.validate_command("cmd", ["/c", "rmdir /s /q c:"])

    def test_secret_redaction(self):
        data = {
            "name": "project",
            "api_key": "secret-key-12345",
            "db_password": "superpassword",
            "nested": {"token": "bearer-token"}
        }
        redacted = SecretRedactor.sanitize_dict(data)
        self.assertEqual(redacted["api_key"], "[REDACTED]")
        self.assertEqual(redacted["db_password"], "[REDACTED]")
        self.assertEqual(redacted["nested"]["token"], "[REDACTED]")
        self.assertEqual(redacted["name"], "project")

    def test_authentication_and_authorization(self):
        auth_provider = AuthenticationProvider()
        res = auth_provider.authenticate({"authorization": "Bearer dev-token-a"})
        self.assertEqual(res.status.value, "AUTHENTICATED")
        self.assertEqual(res.principal.principal_id, "principal-a")

        authz = AuthorizationPolicy()
        dec = authz.authorize(res.principal, Action.REQUEST_READ, Resource.REQUEST, resource_owner_id="principal-a")
        self.assertTrue(dec.allowed)

        dec_denied = authz.authorize(res.principal, Action.REQUEST_READ, Resource.REQUEST, resource_owner_id="principal-b")
        self.assertFalse(dec_denied.allowed)


    def test_command_policy_finding2_regressions(self):
        # 1. Allowed executables (bare and .exe)
        CommandPolicy.validate_command("python", ["script.py"])
        CommandPolicy.validate_command("python.exe", ["script.py"])
        CommandPolicy.validate_command("git", ["status"])
        CommandPolicy.validate_command("git.exe", ["status"])
        CommandPolicy.validate_command("herramienta.exe", ["--option"])

        # 2. Blocked shells (bare and .exe variants, case insensitive)
        forbidden_shells = [
            "cmd", "cmd.exe", "CMD.EXE",
            "powershell", "powershell.exe", "POWERSHELL.EXE",
            "pwsh", "pwsh.exe", "PWSH.EXE",
            r"C:\Windows\System32\cmd.exe",
            "C:/Windows/System32/cmd.exe",
            r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
        ]

        for shell_cmd in forbidden_shells:
            with self.assertRaises(CommandPolicyError, msg=f"Shell '{shell_cmd}' should be rejected"):
                CommandPolicy.validate_command(shell_cmd, ["/c", "echo test"])

        # 3. Shell syntax, pipes, redirections, chaining
        shell_operator_args = [
            ["status", "|", "grep"],
            ["script.py", ">", "out.txt"],
            ["script.py", "<", "in.txt"],
            ["arg1", "&&", "arg2"],
            ["arg1", "||", "arg2"],
            ["arg1; arg2"],
        ]

        for op_args in shell_operator_args:
            with self.assertRaises(CommandPolicyError, msg=f"Args '{op_args}' should be rejected"):
                CommandPolicy.validate_command("git", op_args)

        # 4. Inline -c disallow
        with self.assertRaises(CommandPolicyError):
            CommandPolicy.validate_command("python", ["-c", "print(1)"])
        with self.assertRaises(CommandPolicyError):
            CommandPolicy.validate_command("python.exe", ["-c", "print(1)"])

if __name__ == "__main__":
    unittest.main()
