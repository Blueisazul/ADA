"""
ADA 0.5-D Step 1 Unit Tests.
Verifies physical propagation of CancellationSignal from SandboxManager to Win32JobManager,
pre-execution cancellation prevention, active process termination, callback cleanup,
and absence of orphan processes.
"""

import os
import sys
import time
import unittest
import tempfile
import shutil
from pathlib import Path

from ada.service.cancellation import CancellationSignal
from ada.tools.execution.sandbox_manager import SandboxManager, ExecutionSpec
from ada.tools.execution.types import ExecutionMode
from ada.tools.execution.sandbox import NetworkMode


class TestCancellationPropagation(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.workspace = Path(self.tmp_dir).resolve()

    def tearDown(self):
        if os.path.exists(self.tmp_dir):
            shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_cancellation_signal_none_preserves_default_behavior(self):
        """A. cancellation_signal=None preserves existing successful execution behavior."""
        if sys.platform != "win32":
            self.skipTest("Win32JobManager tests are Windows-specific")

        spec = ExecutionSpec(
            executable=sys.executable,
            arguments=("-c", "print('hello_ada_05d')"),
            cwd=self.workspace,
            network_mode=NetworkMode.DENY,
            execution_mode=ExecutionMode.HOST_CONTAINED,
        )
        manager = SandboxManager()
        result = manager.execute(spec, cancellation_signal=None)

        self.assertEqual(result.exit_code, 0)
        self.assertIn("hello_ada_05d", result.stdout)
        self.assertFalse(result.cancelled)
        self.assertFalse(result.timed_out)

    def test_pre_execution_cancellation_prevents_process_spawn(self):
        """B. Pre-execution active CancellationSignal prevents process spawn entirely."""
        if sys.platform != "win32":
            self.skipTest("Win32JobManager tests are Windows-specific")

        signal = CancellationSignal()
        signal.request()

        # Marker file that python script would create if spawned
        marker_file = self.workspace / "spawned_marker.txt"
        cmd_code = f"with open(r'{marker_file}', 'w') as f: f.write('SPAWNED')"

        spec = ExecutionSpec(
            executable=sys.executable,
            arguments=("-c", cmd_code),
            cwd=self.workspace,
            network_mode=NetworkMode.DENY,
            execution_mode=ExecutionMode.HOST_CONTAINED,
        )
        manager = SandboxManager()
        result = manager.execute(spec, cancellation_signal=signal)

        self.assertTrue(result.cancelled)
        self.assertEqual(result.duration_ms, 0)
        self.assertFalse(marker_file.exists(), "Process must NOT have been spawned!")

    def test_active_cancellation_during_execution_terminates_job(self):
        """C & D. Active cancellation during execution terminates process via Job Object."""
        if sys.platform != "win32":
            self.skipTest("Win32JobManager tests are Windows-specific")

        signal = CancellationSignal()

        # Command that sleeps for 10 seconds
        cmd_code = "import time; time.sleep(10)"
        spec = ExecutionSpec(
            executable=sys.executable,
            arguments=("-c", cmd_code),
            cwd=self.workspace,
            timeout_seconds=30.0,
            network_mode=NetworkMode.DENY,
            execution_mode=ExecutionMode.HOST_CONTAINED,
        )

        import threading

        def _cancel_after_delay():
            time.sleep(0.3)
            signal.request()

        cancel_thread = threading.Thread(target=_cancel_after_delay, daemon=True)
        cancel_thread.start()

        start_t = time.monotonic()
        manager = SandboxManager()
        result = manager.execute(spec, cancellation_signal=signal)
        elapsed = time.monotonic() - start_t

        cancel_thread.join(timeout=2.0)

        self.assertTrue(result.cancelled)
        self.assertLess(elapsed, 5.0, "Execution should have terminated rapidly upon cancellation")

    def test_callback_is_cleaned_up_after_execution(self):
        """E. CancellationSignal callback is unregistered cleanly after execution completes."""
        if sys.platform != "win32":
            self.skipTest("Win32JobManager tests are Windows-specific")

        signal = CancellationSignal()
        self.assertEqual(len(signal._callbacks), 0)

        spec = ExecutionSpec(
            executable=sys.executable,
            arguments=("-c", "print('done')"),
            cwd=self.workspace,
            network_mode=NetworkMode.DENY,
            execution_mode=ExecutionMode.HOST_CONTAINED,
        )
        manager = SandboxManager()
        result = manager.execute(spec, cancellation_signal=signal)

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(len(signal._callbacks), 0, "Callback list must be empty after execution")

    def test_no_orphan_process_after_cancellation(self):
        """F. Physical verification that child process is not running after cancellation."""
        if sys.platform != "win32":
            self.skipTest("Win32JobManager tests are Windows-specific")

        pid_file = self.workspace / "child_pid.txt"
        cmd_code = (
            "import os, time\n"
            f"with open(r'{pid_file}', 'w') as f:\n"
            "    f.write(str(os.getpid()))\n"
            "    f.flush()\n"
            "time.sleep(10)\n"
        )

        signal = CancellationSignal()
        spec = ExecutionSpec(
            executable=sys.executable,
            arguments=("-c", cmd_code),
            cwd=self.workspace,
            network_mode=NetworkMode.DENY,
            execution_mode=ExecutionMode.HOST_CONTAINED,
        )

        import threading

        def _cancel_when_pid_written():
            for _ in range(100):
                try:
                    if pid_file.exists() and pid_file.stat().st_size > 0:
                        signal.request()
                        return
                except Exception:
                    pass
                time.sleep(0.05)
            signal.request()

        cancel_thread = threading.Thread(target=_cancel_when_pid_written, daemon=True)
        cancel_thread.start()

        manager = SandboxManager()
        result = manager.execute(spec, cancellation_signal=signal)
        cancel_thread.join(timeout=2.0)

        self.assertTrue(result.cancelled)
        self.assertTrue(pid_file.exists(), "Child PID file should have been written")

        child_pid = int(pid_file.read_text().strip())

        # Check if child process PID is still running using Win32 API / os.kill
        process_running = True
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes
            kernel32 = ctypes.windll.kernel32
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, child_pid)
            if not handle:
                process_running = False
            else:
                try:
                    exit_code = wintypes.DWORD()
                    if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                        process_running = (exit_code.value == STILL_ACTIVE)
                    else:
                        process_running = False
                finally:
                    kernel32.CloseHandle(handle)
        else:
            try:
                os.kill(child_pid, 0)
                process_running = True
            except OSError:
                process_running = False

        self.assertFalse(
            process_running,
            f"Child process PID {child_pid} must be terminated and not orphaned!",
        )


if __name__ == "__main__":
    unittest.main()
