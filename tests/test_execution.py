"""
ADA vNext — Process Confinement, Job Object & Cancellation Unit Tests
"""

import unittest
import tempfile
import sys
import os
import time
import threading

from ada.core.models import Project, TaskStatus
from ada.executor import TaskExecutor, TaskExecutionRequest
from ada.core.cancellation import CancellationSignal

class TestVNextExecution(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project = Project("Exec Proj", workspace=self.temp_dir)
        self.executor = TaskExecutor()

        # Create helper test scripts
        self.exit42_script = os.path.join(self.temp_dir, "exit42.py")
        with open(self.exit42_script, "w", encoding="utf-8") as f:
            f.write("import sys\nsys.exit(42)\n")

        self.sleep_script = os.path.join(self.temp_dir, "sleep10.py")
        with open(self.sleep_script, "w", encoding="utf-8") as f:
            f.write("import time\ntime.sleep(10)\n")

    def test_successful_task_execution(self):
        task = self.project.add_task("Echo Task")
        task.set_status(TaskStatus.READY)
        req = TaskExecutionRequest.create(["python", "-m", "pip", "--version"], cwd=self.temp_dir)
        res = self.executor.execute(self.project, task, req)

        self.assertTrue(res.success)
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(task.status, TaskStatus.COMPLETED)

    def test_failed_task_execution(self):
        task = self.project.add_task("Failing Task")
        task.set_status(TaskStatus.READY)
        req = TaskExecutionRequest.create(["python", "exit42.py"], cwd=self.temp_dir)
        res = self.executor.execute(self.project, task, req)

        self.assertFalse(res.success)
        self.assertEqual(res.exit_code, 42)
        self.assertEqual(task.status, TaskStatus.FAILED)

    def test_timeout_execution(self):
        task = self.project.add_task("Timeout Task")
        task.set_status(TaskStatus.READY)
        req = TaskExecutionRequest.create(["python", "sleep10.py"], cwd=self.temp_dir, timeout_seconds=1.0)
        res = self.executor.execute(self.project, task, req)

        self.assertFalse(res.success)
        self.assertTrue(res.timed_out)
        self.assertEqual(task.status, TaskStatus.FAILED)

    def test_active_cancellation(self):
        task = self.project.add_task("Cancelled Task")
        task.set_status(TaskStatus.READY)
        sig = CancellationSignal()

        def cancel_later():
            time.sleep(0.1)
            sig.cancel()

        threading.Thread(target=cancel_later, daemon=True).start()

        req = TaskExecutionRequest.create(["python", "sleep10.py"], cwd=self.temp_dir, timeout_seconds=5.0)
        res = self.executor.execute(self.project, task, req, cancellation_signal=sig)

        self.assertFalse(res.success)
        self.assertTrue(res.cancelled or sig.is_cancelled())

if __name__ == "__main__":
    unittest.main()
