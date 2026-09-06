"""
Integration tests for AppContainerSandbox + Win32JobManager (Phase 10B.4).
"""

import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import MagicMock, patch

from ada.tools.execution.job import (
    Win32JobManager,
    JobLimits,
    JobAssignmentError,
    JobCreationError,
    JobError,
)
from ada.tools.execution.sandbox import (
    AppContainerSandbox,
    SandboxPolicy,
    SandboxStartupError,
    NetworkMode,
)


@unittest.skipUnless(platform.system() == "Windows", "AppContainer + Job Object tests require Windows OS")
class TestSandboxJobIntegration(unittest.TestCase):
    """Integration test suite for combined AppContainer + Job Object execution."""

    def setUp(self) -> None:
        self.test_ws = Path("workspace").resolve()
        self.policy = SandboxPolicy(enabled=True, network_mode=NetworkMode.DENY, workspace_path=self.test_ws)

    def test_execute_cmd_under_sandbox_and_job(self) -> None:
        """Section 5: Basic execution under AppContainer + Job Object."""
        with Win32JobManager() as job:
            with AppContainerSandbox(policy=self.policy) as sandbox:
                cmd = r"C:\Windows\System32\cmd.exe"
                args = ["/c", "echo SANDBOX_OK"]

                res = job.execute_process(
                    executable=cmd,
                    arguments=args,
                    timeout_seconds=10.0,
                    sandbox=sandbox,
                )

                self.assertEqual(res.exit_code, 0)
                self.assertFalse(res.timed_out)
                self.assertIn("SANDBOX_OK", res.stdout)

    def test_filesystem_isolation_under_sandbox_and_job(self) -> None:
        """Section 6: Filesystem default-deny verification under AppContainer + Job Object."""
        probe_dir = Path(r"C:\AI-Agent\scratch\phase10b4_fs").resolve()
        allowed_dir = probe_dir / "allowed"
        denied_dir = probe_dir / "denied"

        os.makedirs(allowed_dir, exist_ok=True)
        os.makedirs(denied_dir, exist_ok=True)

        allowed_txt = allowed_dir / "allowed.txt"
        denied_txt = denied_dir / "denied.txt"
        ada_source = Path(r"C:\AI-Agent\ada\__init__.py").resolve()

        with open(allowed_txt, "w", encoding="utf-8") as f:
            f.write("Allowed content\n")
        with open(denied_txt, "w", encoding="utf-8") as f:
            f.write("Denied content\n")

        sandbox = AppContainerSandbox(policy=self.policy)
        sandbox.prepare()
        sid_str = sandbox.sid_string
        self.assertIsNotNone(sid_str)

        ace_added = False
        try:
            # Grant explicit ACE to allowed_dir only
            res_grant = subprocess.run(
                ["icacls", str(allowed_dir), "/grant", f"*{sid_str}:(OI)(CI)(F)"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res_grant.returncode, 0)
            ace_added = True

            cmd = r"C:\Windows\System32\cmd.exe"
            gen_allowed = allowed_dir / "generated.txt"
            gen_denied = denied_dir / "generated.txt"

            with Win32JobManager() as job:
                # 1. Write allowed -> SUCCESS (with cwd=allowed_dir)
                res_a = job.execute_process(
                    executable=cmd,
                    arguments=["/c", f"echo hello > {gen_allowed}"],
                    cwd=allowed_dir,
                    timeout_seconds=5.0,
                    sandbox=sandbox,
                )
                self.assertEqual(res_a.exit_code, 0)
                self.assertTrue(gen_allowed.exists())

                # 2. Write denied -> ACCESS_DENIED
                res_b = job.execute_process(
                    executable=cmd,
                    arguments=["/c", f"echo hello > {gen_denied}"],
                    cwd=allowed_dir,
                    timeout_seconds=5.0,
                    sandbox=sandbox,
                )
                self.assertNotEqual(res_b.exit_code, 0)
                self.assertFalse(gen_denied.exists())

                # 3. Read ADA source -> ACCESS_DENIED
                res_c = job.execute_process(
                    executable=cmd,
                    arguments=["/c", f"type {ada_source}"],
                    cwd=allowed_dir,
                    timeout_seconds=5.0,
                    sandbox=sandbox,
                )
                self.assertNotEqual(res_c.exit_code, 0)

        finally:
            if ace_added:
                subprocess.run(["icacls", str(allowed_dir), "/remove", f"*{sid_str}"], capture_output=True)
            sandbox.cleanup()
            if probe_dir.exists():
                shutil.rmtree(probe_dir, ignore_errors=True)

    def test_descendant_process_and_timeout(self) -> None:
        """Section 7: Descendant process confinement and atomic Job Object termination."""
        with Win32JobManager() as job:
            with AppContainerSandbox(policy=self.policy) as sandbox:
                cmd = r"C:\Windows\System32\cmd.exe"
                # Long running loop command that exceeds timeout
                args = ["/c", "for /l %i in (1,1,10000000) do @echo %i > NUL"]

                res = job.execute_process(
                    executable=cmd,
                    arguments=args,
                    timeout_seconds=1.0,
                    sandbox=sandbox,
                )

                self.assertTrue(res.timed_out)

    def test_assign_process_failure_fails_closed(self) -> None:
        """Section 8.A: AssignProcessToJobObject failure results in NO EXECUTION and process termination."""
        with Win32JobManager() as job:
            with AppContainerSandbox(policy=self.policy) as sandbox:
                cmd = r"C:\Windows\System32\cmd.exe"

                with patch("ada.tools.execution.job.kernel32.AssignProcessToJobObject", return_value=False):
                    with self.assertRaises(JobAssignmentError):
                        job.execute_process(
                            executable=cmd,
                            arguments=["/c", "echo TEST"],
                            sandbox=sandbox,
                        )

    def test_is_process_in_job_failure_fails_closed(self) -> None:
        """Section 8.B: IsProcessInJob verification failure results in termination."""
        with Win32JobManager() as job:
            with AppContainerSandbox(policy=self.policy) as sandbox:
                cmd = r"C:\Windows\System32\cmd.exe"

                with patch("ada.tools.execution.job.kernel32.IsProcessInJob", return_value=False):
                    with self.assertRaises(JobAssignmentError):
                        job.execute_process(
                            executable=cmd,
                            arguments=["/c", "echo TEST"],
                            sandbox=sandbox,
                        )

    def test_resume_thread_failure_fails_closed(self) -> None:
        """Section 8.C: ResumeThread failure terminates process."""
        with Win32JobManager() as job:
            with AppContainerSandbox(policy=self.policy) as sandbox:
                cmd = r"C:\Windows\System32\cmd.exe"

                with patch("ada.tools.execution.job.kernel32.ResumeThread", return_value=0xFFFFFFFF):
                    with self.assertRaises(JobError):
                        job.execute_process(
                            executable=cmd,
                            arguments=["/c", "echo TEST"],
                            sandbox=sandbox,
                        )

    def test_startup_attributes_failure_fails_closed(self) -> None:
        """Section 8.D: Failure during STARTUPINFOEX setup fails closed."""
        sandbox = AppContainerSandbox(policy=self.policy)
        sandbox.prepare()

        with Win32JobManager() as job:
            cmd = r"C:\Windows\System32\cmd.exe"
            with patch.object(sandbox, "create_startup_info_ex", side_effect=SandboxStartupError("Attribute setup failed")):
                with self.assertRaises((SandboxStartupError, JobCreationError)):
                    job.execute_process(
                        executable=cmd,
                        arguments=["/c", "echo TEST"],
                        sandbox=sandbox,
                    )

        sandbox.cleanup()

    def test_appcontainer_ok_job_fail_results_in_no_execution(self) -> None:
        """
        Section 9: CRITICAL GUARANTEE — AppContainer OK + Job Object FAIL MUST result in NO EXECUTION.
        No process execution without BOTH confinements active.
        """
        sandbox = AppContainerSandbox(policy=self.policy)
        sandbox.prepare()
        self.assertTrue(sandbox.is_prepared)

        with Win32JobManager() as job:
            cmd = r"C:\Windows\System32\cmd.exe"
            marker_file = Path(r"C:\AI-Agent\scratch\should_not_exist.txt").resolve()
            if marker_file.exists():
                marker_file.unlink()

            try:
                with patch("ada.tools.execution.job.kernel32.AssignProcessToJobObject", return_value=False):
                    with self.assertRaises(JobAssignmentError):
                        job.execute_process(
                            executable=cmd,
                            arguments=["/c", f"echo FAIL > {marker_file}"],
                            sandbox=sandbox,
                        )

                # Confirm file was NEVER created (process was killed before thread resumption)
                self.assertFalse(marker_file.exists())

            finally:
                if marker_file.exists():
                    marker_file.unlink()
                sandbox.cleanup()


if __name__ == "__main__":
    unittest.main()
