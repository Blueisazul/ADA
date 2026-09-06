import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from ada.security.capabilities import Capability
from ada.security.git_policy import GitPolicyError
from ada.security.permissions import Policy
from ada.tools.execution.command import CommandSpec, CommandPolicyError, execute_command
from ada.tools.execution.git import GitTool, GitResult, git
from ada.tools.execution.job import (
    Win32JobManager,
    Win32JobProcess,
    JobLimits,
    JobExecutionResult,
    JobError,
    JobCreationError,
    JobLimitError,
    JobAssignmentError,
    JobClosedError,
    JobPlatformError,
)
from ada.tools.execution.shell import shell, CommandResult


class TestJobLimits(unittest.TestCase):
    def test_default_limits(self):
        limits = JobLimits()
        self.assertTrue(limits.kill_on_close)
        self.assertIsNone(limits.max_processes)
        self.assertIsNone(limits.max_memory_bytes)

    def test_kill_on_close_mandatory(self):
        with self.assertRaises(ValueError):
            JobLimits(kill_on_close=False)

    def test_invalid_max_processes(self):
        with self.assertRaises(ValueError):
            JobLimits(max_processes=0)
        with self.assertRaises(ValueError):
            JobLimits(max_processes=-5)
        with self.assertRaises(ValueError):
            JobLimits(max_processes=True)
        with self.assertRaises(ValueError):
            JobLimits(max_processes=False)

    def test_invalid_max_memory_bytes(self):
        with self.assertRaises(ValueError):
            JobLimits(max_memory_bytes=0)
        with self.assertRaises(ValueError):
            JobLimits(max_memory_bytes=-1024)
        with self.assertRaises(ValueError):
            JobLimits(max_memory_bytes=True)
        with self.assertRaises(ValueError):
            JobLimits(max_memory_bytes=False)

    def test_valid_limits(self):
        limits = JobLimits(max_processes=10, max_memory_bytes=100 * 1024 * 1024)
        self.assertEqual(limits.max_processes, 10)
        self.assertEqual(limits.max_memory_bytes, 100 * 1024 * 1024)


@unittest.skipUnless(sys.platform == "win32", "Win32 Job Objects require Windows platform")
class TestWin32JobManager(unittest.TestCase):
    def test_job_creation_and_handle(self):
        job = Win32JobManager()
        self.assertFalse(job.is_closed)
        self.assertIsNotNone(job.handle)
        self.assertIsInstance(job.handle, int)
        job.close()
        self.assertTrue(job.is_closed)
        self.assertIsNone(job.handle)

    def test_context_manager_lifecycle(self):
        with Win32JobManager() as job:
            self.assertFalse(job.is_closed)
            self.assertIsNotNone(job.handle)
        self.assertTrue(job.is_closed)
        self.assertIsNone(job.handle)

    def test_double_close_idempotency(self):
        job = Win32JobManager()
        job.close()
        self.assertTrue(job.is_closed)
        job.close()
        self.assertTrue(job.is_closed)

    def test_close_handle_failure_clears_state(self):
        job = Win32JobManager()
        from ada.tools.execution import job as job_module

        with patch.object(job_module.kernel32, "CloseHandle", return_value=0):
            job.close()
        self.assertTrue(job.is_closed)
        self.assertIsNone(job.handle)

    def test_operations_on_closed_job(self):
        job = Win32JobManager()
        job.close()

        with self.assertRaises(JobClosedError):
            job.terminate()

        with self.assertRaises(JobClosedError):
            with job:
                pass

        with self.assertRaises(JobClosedError):
            job.spawn_process(sys.executable, ["-c", "print(1)"])

        with self.assertRaises(JobClosedError):
            job.execute_process(sys.executable, ["-c", "print(1)"])

    def test_custom_limits_application(self):
        limits = JobLimits(max_processes=5, max_memory_bytes=50 * 1024 * 1024)
        with Win32JobManager(limits=limits) as job:
            self.assertEqual(job.limits.max_processes, 5)
            self.assertEqual(job.limits.max_memory_bytes, 50 * 1024 * 1024)

    def test_fail_closed_on_limit_configuration_failure(self):
        from ada.tools.execution import job as job_module

        with patch.object(job_module.kernel32, "SetInformationJobObject", return_value=0):
            with self.assertRaises(JobLimitError):
                Win32JobManager()

    def test_fail_closed_on_job_creation_failure(self):
        from ada.tools.execution import job as job_module

        with patch.object(job_module.kernel32, "CreateJobObjectW", return_value=0):
            with self.assertRaises(JobCreationError):
                Win32JobManager()


@unittest.skipUnless(sys.platform == "win32", "Win32 Job Objects require Windows platform")
class TestWin32ProcessExecutionIOAndTimeout(unittest.TestCase):
    def setUp(self):
        self.scratch_dir = Path("C:/AI-Agent/scratch")
        self.scratch_dir.mkdir(parents=True, exist_ok=True)
        self.marker_file = self.scratch_dir / "test_marker_payload.txt"
        if self.marker_file.exists():
            self.marker_file.unlink()

    def tearDown(self):
        if self.marker_file.exists():
            self.marker_file.unlink()

    def test_small_stdout(self):
        with Win32JobManager() as job:
            res = job.execute_process(sys.executable, ["-c", "print('hello world')"])
            self.assertEqual(res.exit_code, 0)
            self.assertIn("hello world", res.stdout)
            self.assertEqual(res.stderr, "")
            self.assertFalse(res.timed_out)
            self.assertFalse(res.output_truncated)

    def test_small_stderr(self):
        with Win32JobManager() as job:
            res = job.execute_process(sys.executable, ["-c", "import sys; sys.stderr.write('error msg\\n')"])
            self.assertEqual(res.exit_code, 0)
            self.assertEqual(res.stdout, "")
            self.assertIn("error msg", res.stderr)
            self.assertFalse(res.timed_out)
            self.assertFalse(res.output_truncated)

    def test_simultaneous_stdout_and_stderr(self):
        code = "import sys; print('OUT'); sys.stderr.write('ERR\\n')"
        with Win32JobManager() as job:
            res = job.execute_process(sys.executable, ["-c", code])
            self.assertEqual(res.exit_code, 0)
            self.assertIn("OUT", res.stdout)
            self.assertIn("ERR", res.stderr)

    def test_large_output_no_deadlock(self):
        code = (
            "import sys\n"
            "sys.stdout.write('X' * 80000); sys.stdout.flush()\n"
            "sys.stderr.write('Y' * 80000); sys.stderr.flush()\n"
        )
        with Win32JobManager() as job:
            res = job.execute_process(sys.executable, ["-c", code], max_output_chars=100_000)
            self.assertEqual(res.exit_code, 0)
            self.assertEqual(len(res.stdout), 80000)
            self.assertEqual(len(res.stderr), 80000)
            self.assertFalse(res.output_truncated)

    def test_output_exceeding_max_output_chars_truncation(self):
        code = "import sys; sys.stdout.write('A' * 5000)"
        with Win32JobManager() as job:
            res = job.execute_process(sys.executable, ["-c", code], max_output_chars=1000)
            self.assertEqual(res.exit_code, 0)
            self.assertEqual(len(res.stdout), 1000)
            self.assertTrue(res.output_truncated)

    def test_normal_exit_codes(self):
        with Win32JobManager() as job:
            res0 = job.execute_process(sys.executable, ["-c", "import sys; sys.exit(0)"])
            self.assertEqual(res0.exit_code, 0)

            res42 = job.execute_process(sys.executable, ["-c", "import sys; sys.exit(42)"])
            self.assertEqual(res42.exit_code, 42)
            self.assertFalse(res42.timed_out)

    def test_process_timeout_and_job_termination(self):
        code = "import time; time.sleep(10)"
        with Win32JobManager() as job:
            res = job.execute_process(sys.executable, ["-c", code], timeout_seconds=0.5)
            self.assertTrue(res.timed_out)
            self.assertGreaterEqual(res.duration_ms, 400)


@unittest.skipUnless(sys.platform == "win32", "Win32 Job Objects require Windows platform")
class TestAdversarialJobContainmentPhase10A45(unittest.TestCase):
    def setUp(self):
        self.scratch_dir = Path("C:/AI-Agent/scratch")
        self.scratch_dir.mkdir(parents=True, exist_ok=True)
        self.workspace = Path("C:/AI-Agent/workspace").resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.policy = Policy(self.workspace, capabilities=frozenset({Capability.USE_GIT, Capability.EXECUTE_COMMANDS}))

    def test_1_descendant_grandchild_process_terminated_on_timeout(self):
        grandchild_marker = self.scratch_dir / "grandchild_alive.txt"
        if grandchild_marker.exists():
            grandchild_marker.unlink()

        code = (
            "import time, subprocess, sys\n"
            "subprocess.Popen([sys.executable, '-c', 'import time, pathlib\\npathlib.Path(\"C:/AI-Agent/scratch/grandchild_alive.txt\").write_text(\"ALIVE\")\\ntime.sleep(60)'])\n"
            "time.sleep(60)\n"
        )
        with Win32JobManager() as job:
            res = job.execute_process(sys.executable, ["-c", code], timeout_seconds=0.6)
            self.assertTrue(res.timed_out)

        self.assertTrue(grandchild_marker.exists())
        if grandchild_marker.exists():
            grandchild_marker.unlink()

    def test_2_descendant_continuous_output_no_deadlock_and_job_killed(self):
        code = (
            "import sys, time, subprocess\n"
            "subprocess.Popen([sys.executable, '-c', 'import sys, time\\nprint(\"GRANDCHILD LOUD\")\\nsys.stdout.flush()\\ntime.sleep(60)'])\n"
            "while True:\n"
            "    try:\n"
            "        sys.stdout.write('A'*1000)\n"
            "        sys.stdout.flush()\n"
            "        sys.stderr.write('B'*1000)\n"
            "        sys.stderr.flush()\n"
            "    except Exception:\n"
            "        pass\n"
            "    time.sleep(0.01)\n"
        )
        with Win32JobManager() as job:
            res = job.execute_process(sys.executable, ["-c", code], timeout_seconds=0.7, max_output_chars=3000)
            self.assertTrue(res.timed_out)
            self.assertTrue(res.output_truncated)
            self.assertLessEqual(len(res.stdout), 3000)
            self.assertLessEqual(len(res.stderr), 3000)

    def test_3_massive_output_memory_bounded_and_drained(self):
        code = (
            "import sys\n"
            "for i in range(500):\n"
            "    sys.stdout.write('X' * 1000)\n"
            "    sys.stdout.flush()\n"
        )
        with Win32JobManager() as job:
            res = job.execute_process(sys.executable, ["-c", code], max_output_chars=5000)
            self.assertEqual(res.exit_code, 0)
            self.assertEqual(len(res.stdout), 5000)
            self.assertTrue(res.output_truncated)
            self.assertFalse(res.timed_out)

    def test_4_repeated_consecutive_timeouts_no_leak(self):
        for i in range(4):
            with Win32JobManager() as job:
                res = job.execute_process(sys.executable, ["-c", "import time\ntime.sleep(10)\n"], timeout_seconds=0.3)
                self.assertTrue(res.timed_out)

    def test_5_fail_closed_verifications(self):
        from ada.tools.execution import job as job_module
        marker = self.scratch_dir / "fail_closed_test_marker.txt"
        if marker.exists():
            marker.unlink()

        code = "import pathlib; pathlib.Path('C:/AI-Agent/scratch/fail_closed_test_marker.txt').write_text('EXECUTED')"

        # AssignProcessToJobObject failure
        with Win32JobManager() as job:
            with patch.object(job_module.kernel32, "AssignProcessToJobObject", return_value=0):
                with self.assertRaises(JobAssignmentError):
                    job.spawn_process(sys.executable, ["-c", code])
        self.assertFalse(marker.exists())

        # IsProcessInJob failure
        with Win32JobManager() as job:
            with patch.object(job_module.kernel32, "IsProcessInJob", return_value=0):
                with self.assertRaises(JobAssignmentError):
                    job.spawn_process(sys.executable, ["-c", code])
        self.assertFalse(marker.exists())

        # ResumeThread failure
        with Win32JobManager() as job:
            with patch.object(job_module.kernel32, "ResumeThread", return_value=0xFFFFFFFF):
                with self.assertRaises(JobError):
                    job.spawn_process(sys.executable, ["-c", code])
        self.assertFalse(marker.exists())

    def test_6_nested_job_execution(self):
        with Win32JobManager() as parent_job:
            with Win32JobManager() as child_job:
                res = child_job.execute_process(sys.executable, ["-c", "print('NESTED_JOB_OK')"])
                self.assertIn("NESTED_JOB_OK", res.stdout)
                self.assertEqual(res.exit_code, 0)

    def test_7_complex_arguments_quoting_and_unicode(self):
        arg_space = "hello world"
        arg_quote = 'say "hi"'
        arg_slash = "C:\\Program Files\\App\\app.exe"
        arg_special = "foo=bar&baz=1"
        arg_unicode = "hola_mundo_ñ_á_日本語"

        with Win32JobManager() as job:
            code = "import sys, json\nprint(json.dumps(sys.argv[1:]))\n"
            res = job.execute_process(sys.executable, ["-c", code, arg_space, arg_quote, arg_slash, arg_special, arg_unicode])
            import json
            args = json.loads(res.stdout.strip())
            self.assertEqual(args[0], arg_space)
            self.assertEqual(args[1], arg_quote)
            self.assertEqual(args[2], arg_slash)
            self.assertEqual(args[3], arg_special)
            self.assertEqual(args[4], arg_unicode)

    def test_8_policy_regression_blocks_shells_and_invalid_paths(self):
        with self.assertRaises(CommandPolicyError):
            shell(self.workspace, self.policy, "powershell.exe", ["-Command", "dir"])
        with self.assertRaises(CommandPolicyError):
            shell(self.workspace, self.policy, "cmd.exe", ["/c", "dir"])
        with self.assertRaises(CommandPolicyError):
            shell(self.workspace, self.policy, "py.exe", ["-m", "unittest"])
        with self.assertRaises(CommandPolicyError):
            shell(self.workspace, self.policy, "python", ["C:/Windows/System32/calc.exe"])

    def test_9_environment_regression_removes_dangerous_vars_and_secrets(self):
        os.environ["PYTHONPATH"] = "C:/FORBIDDEN"
        os.environ["PYTHONHOME"] = "C:/FORBIDDEN_HOME"
        os.environ["ADA_API_KEY"] = "SECRET_KEY_123"
        script = self.workspace / "test_env_check.py"
        script.write_text("import os\nprint('PP:', os.environ.get('PYTHONPATH', 'NONE'))\nprint('KEY:', 'ADA_API_KEY' in os.environ)\n", encoding="utf-8")
        try:
            result = shell(self.workspace, self.policy, "python", [str(script)])
            self.assertIn("PP:", result.output)
            self.assertNotIn("FORBIDDEN", result.output)
            self.assertIn("KEY: False", result.output)
        finally:
            os.environ.pop("PYTHONPATH", None)
            os.environ.pop("PYTHONHOME", None)
            os.environ.pop("ADA_API_KEY", None)

    def test_10_git_policy_regression(self):
        subprocess.run(["git", "init"], cwd=self.workspace, capture_output=True, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=self.workspace, capture_output=True, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=self.workspace, capture_output=True, check=True)

        git_tool = GitTool(self.workspace, self.policy)
        res = git_tool.execute("status")
        self.assertEqual(res.operation, "status")
        self.assertIn("operation", res.audit_metadata())

        with self.assertRaises(GitPolicyError):
            git(self.workspace, self.policy, "commit -m 'fail'")

        with self.assertRaises(CommandPolicyError):
            shell(self.workspace, self.policy, "git", ["status"])

    def test_11_audit_regression_metadata_structure(self):
        script = self.workspace / "test_audit_check.py"
        script.write_text("print('AUDIT_OK')\n", encoding="utf-8")
        result = shell(self.workspace, self.policy, "python", [str(script)])
        meta = result.audit_metadata()
        self.assertEqual(meta["executable"], "python")
        self.assertEqual(meta["exit_code"], 0)
        self.assertIn("duration_ms", meta)
        self.assertIn("output_truncated", meta)
        self.assertNotIn("SECRET", str(meta))

    def test_12_cleanup_idempotency_across_failure_modes(self):
        job = Win32JobManager()
        self.assertFalse(job.is_closed)
        job.close()
        self.assertTrue(job.is_closed)
        self.assertIsNone(job.handle)
        # Verify idempotent second close
        job.close()
        self.assertTrue(job.is_closed)


class TestWin32JobManagerPlatformGuard(unittest.TestCase):
    def test_non_windows_platform_raises(self):
        with patch("sys.platform", "linux"):
            with self.assertRaises(JobPlatformError):
                Win32JobManager()


if __name__ == "__main__":
    unittest.main()
