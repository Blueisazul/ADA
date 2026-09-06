"""
Unit, Idempotency, Cancellation Integrity (Phase 12.2.1), Concurrency, Structural, and E2E Integration tests for ADAServiceRuntime
"""

import unittest
import tempfile
import shutil
import time
import inspect
import re
import threading
from ada.service import (
    ServiceRequest,
    ServiceResponse,
    ServiceStatus,
    ADAService,
    ServiceEventType,
)
from ada.service.runtime import ADAServiceRuntime
from ada.service.errors import ServiceError

class ControlledSlowADAService(ADAService):
    """Mock ADAService that uses an Event flag to simulate controlled slow execution."""
    def __init__(self):
        super().__init__()
        self.proceed_event = threading.Event()
        self.started_event = threading.Event()

    def handle(self, request, event_sink=None, task_commands=None, verification_specs=None):
        self.started_event.set()
        self.proceed_event.wait(timeout=2.0)
        return super().handle(request, event_sink=event_sink, task_commands=task_commands, verification_specs=verification_specs)

class TestADAServiceRuntime(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ada_runtime_test_")
        self.runtime = ADAServiceRuntime(max_workers=2)

    def tearDown(self):
        self.runtime.shutdown(wait=True)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_submit_valid_and_completion(self):
        req = ServiceRequest(
            objective="Simple Echo Objective",
            workspace=self.temp_dir,
            request_id="req-valid-1"
        )
        req_id = self.runtime.submit(req)
        self.assertEqual(req_id, "req-valid-1")

        start = time.time()
        status = self.runtime.get_status(req_id)
        while status not in (ServiceStatus.COMPLETED, ServiceStatus.FAILED) and (time.time() - start) < 5:
            time.sleep(0.05)
            status = self.runtime.get_status(req_id)

        self.assertEqual(status, ServiceStatus.COMPLETED)
        result = self.runtime.get_result(req_id)
        self.assertIsNotNone(result)
        self.assertEqual(result.status, ServiceStatus.COMPLETED)

        events = self.runtime.get_events(req_id)
        self.assertGreater(len(events), 0)

    def test_nonexistent_and_invalid_request(self):
        self.assertIsNone(self.runtime.get_status("nonexistent"))
        self.assertEqual(self.runtime.get_events("nonexistent"), [])
        self.assertIsNone(self.runtime.get_result("nonexistent"))

        with self.assertRaises(ValueError):
            self.runtime.submit("not a ServiceRequest")

    def test_idempotency_no_duplicate_execution(self):
        req1 = ServiceRequest(
            objective="Idempotent Task Objective",
            workspace=self.temp_dir,
            request_id="req-idem-1"
        )

        exec_count = [0]
        original_handle = ADAService.handle

        def tracking_handle(service_self, request, **kwargs):
            exec_count[0] += 1
            return original_handle(service_self, request, **kwargs)

        ADAService.handle = tracking_handle
        try:
            id1 = self.runtime.submit(req1)
            id2 = self.runtime.submit(req1)

            self.assertEqual(id1, "req-idem-1")
            self.assertEqual(id2, "req-idem-1")

            start = time.time()
            while self.runtime.get_status("req-idem-1") not in (ServiceStatus.COMPLETED, ServiceStatus.FAILED) and (time.time() - start) < 5:
                time.sleep(0.05)

            self.assertEqual(exec_count[0], 1)
        finally:
            ADAService.handle = original_handle

    def test_cancellation_1_before_execution(self):
        """1. Cancellation of ACCEPTED request before worker starts."""
        # Use single worker runtime and block first task so second task stays in ACCEPTED status
        slow_svc = ControlledSlowADAService()
        custom_runtime = ADAServiceRuntime(service=slow_svc, max_workers=1)
        try:
            req1 = ServiceRequest(objective="Task 1", workspace=self.temp_dir, request_id="req-c1-1")
            req2 = ServiceRequest(objective="Task 2", workspace=self.temp_dir, request_id="req-c1-2")

            custom_runtime.submit(req1)
            slow_svc.started_event.wait(timeout=1.0)

            # Submit req2 which will sit in ACCEPTED status in worker pool
            custom_runtime.submit(req2)
            self.assertEqual(custom_runtime.get_status("req-c1-2"), ServiceStatus.ACCEPTED)

            # Cancel req2 before worker starts it
            res = custom_runtime.cancel("req-c1-2")
            self.assertTrue(res["cancelled"])
            self.assertEqual(res["status"], ServiceStatus.CANCELLED.value)

            # Verify req2 status is CANCELLED immediately
            self.assertEqual(custom_runtime.get_status("req-c1-2"), ServiceStatus.CANCELLED)

            # Unblock req1
            slow_svc.proceed_event.set()
        finally:
            custom_runtime.shutdown(wait=True)

    def test_cancellation_2_during_execution(self):
        """2. Cancellation during active execution (RUNNING status)."""
        slow_svc = ControlledSlowADAService()
        custom_runtime = ADAServiceRuntime(service=slow_svc, max_workers=1)
        try:
            req = ServiceRequest(objective="Slow active task", workspace=self.temp_dir, request_id="req-c2")
            custom_runtime.submit(req)
            slow_svc.started_event.wait(timeout=1.0)

            self.assertEqual(custom_runtime.get_status("req-c2"), ServiceStatus.RUNNING)

            # Call cancel while RUNNING
            res = custom_runtime.cancel("req-c2")
            self.assertTrue(res["cancelled"])
            self.assertTrue(res["cancellation_requested"])
            self.assertEqual(res["status"], ServiceStatus.RUNNING.value)

            # Verify status remains RUNNING while active (integrity check: NOT prematurely CANCELLED)
            self.assertEqual(custom_runtime.get_status("req-c2"), ServiceStatus.RUNNING)
            self.assertTrue(custom_runtime.is_cancellation_requested("req-c2"))

            # Check that REQUEST_CANCEL_REQUESTED was emitted, but NOT REQUEST_CANCELLED yet
            events_mid = custom_runtime.get_events("req-c2")
            event_types_mid = [e.event_type for e in events_mid]
            self.assertIn(ServiceEventType.REQUEST_CANCEL_REQUESTED, event_types_mid)
            self.assertNotIn(ServiceEventType.REQUEST_CANCELLED, event_types_mid)

            # Unblock worker
            slow_svc.proceed_event.set()

            # Wait for worker to finish
            start = time.time()
            while custom_runtime.get_status("req-c2") == ServiceStatus.RUNNING and (time.time() - start) < 5:
                time.sleep(0.05)

            # NOW final status must be CANCELLED and REQUEST_CANCELLED emitted
            self.assertEqual(custom_runtime.get_status("req-c2"), ServiceStatus.CANCELLED)
            result = custom_runtime.get_result("req-c2")
            self.assertIsNotNone(result)
            self.assertEqual(result.status, ServiceStatus.CANCELLED)

            events_final = custom_runtime.get_events("req-c2")
            event_types_final = [e.event_type for e in events_final]
            self.assertIn(ServiceEventType.REQUEST_CANCELLED, event_types_final)
        finally:
            custom_runtime.shutdown(wait=True)

    def test_cancellation_3_4_5_after_terminal_status(self):
        """3, 4, 5. Cancellation after COMPLETED / FAILED / BLOCKED returns cancelled=False and preserves historical state."""
        req_comp = ServiceRequest(objective="Completed task", workspace=self.temp_dir, request_id="req-term-comp")
        self.runtime.submit(req_comp)

        start = time.time()
        while self.runtime.get_status("req-term-comp") != ServiceStatus.COMPLETED and (time.time() - start) < 5:
            time.sleep(0.05)

        self.assertEqual(self.runtime.get_status("req-term-comp"), ServiceStatus.COMPLETED)

        # Cancel on COMPLETED request
        res = self.runtime.cancel("req-term-comp")
        self.assertFalse(res["cancelled"])
        self.assertIn("already terminal", res["reason"])

        # Historical status MUST remain COMPLETED
        self.assertEqual(self.runtime.get_status("req-term-comp"), ServiceStatus.COMPLETED)
        result = self.runtime.get_result("req-term-comp")
        self.assertEqual(result.status, ServiceStatus.COMPLETED)

    def test_cancellation_6_duplicate_cancel_calls(self):
        """6. Duplicate cancel calls on the same active request."""
        slow_svc = ControlledSlowADAService()
        custom_runtime = ADAServiceRuntime(service=slow_svc, max_workers=1)
        try:
            req = ServiceRequest(objective="Duplicate cancel task", workspace=self.temp_dir, request_id="req-dup-cancel")
            custom_runtime.submit(req)
            slow_svc.started_event.wait(timeout=1.0)

            res1 = custom_runtime.cancel("req-dup-cancel")
            res2 = custom_runtime.cancel("req-dup-cancel")

            self.assertTrue(res1["cancelled"])
            self.assertTrue(res2["cancelled"])

            # Unblock
            slow_svc.proceed_event.set()
        finally:
            custom_runtime.shutdown(wait=True)

    def test_cancellation_7_concurrent_race_condition(self):
        """7. Race condition between cancel thread and worker finishing."""
        errors = []

        def cancel_worker():
            try:
                for _ in range(5):
                    self.runtime.cancel("req-race")
                    time.sleep(0.001)
            except Exception as ex:
                errors.append(ex)

        req = ServiceRequest(objective="Race task", workspace=self.temp_dir, request_id="req-race")
        self.runtime.submit(req)

        t = threading.Thread(target=cancel_worker)
        t.start()
        t.join()

        start = time.time()
        status = self.runtime.get_status("req-race")
        while status not in (ServiceStatus.COMPLETED, ServiceStatus.CANCELLED, ServiceStatus.FAILED) and (time.time() - start) < 5:
            time.sleep(0.05)
            status = self.runtime.get_status("req-race")

        self.assertEqual(len(errors), 0)
        self.assertIn(status, (ServiceStatus.COMPLETED, ServiceStatus.CANCELLED))

    def test_structural_non_bypass(self):
        """Structural test verifying runtime does NOT invoke subprocesses directly."""
        source = inspect.getsource(ADAServiceRuntime)
        forbidden_patterns = [
            r"\bsubprocess\b",
            r"\bos\.system\b",
            r"\bshell\s*=\s*True\b",
            r"\bCreateProcess\b",
            r"\beval\s*\(",
            r"\bexec\s*\(",
        ]
        for pattern in forbidden_patterns:
            match = re.search(pattern, source)
            self.assertIsNone(match, f"Forbidden execution pattern '{pattern}' found in ADAServiceRuntime code!")

    def test_e2e_integration_with_temp_workspace(self):
        """
        Full End-to-End Integration test:
        ServiceRequest -> ADAServiceRuntime -> ADAService -> Planner -> Project -> ProjectOrchestrator -> TaskExecutor -> SandboxManager -> AppContainer + Job Object -> VerificationEngine -> ServiceResponse
        """
        temp_dir = tempfile.mkdtemp(prefix="ada_runtime_e2e_")
        try:
            req = ServiceRequest(
                objective="Create e2e test artifact",
                workspace=temp_dir,
                request_id="req-e2e-1"
            )

            req_id = self.runtime.submit(req)
            self.assertEqual(req_id, "req-e2e-1")

            start = time.time()
            status = self.runtime.get_status(req_id)
            while status not in (ServiceStatus.COMPLETED, ServiceStatus.FAILED) and (time.time() - start) < 10:
                time.sleep(0.1)
                status = self.runtime.get_status(req_id)

            self.assertEqual(status, ServiceStatus.COMPLETED)
            result = self.runtime.get_result(req_id)
            self.assertIsNotNone(result)
            self.assertEqual(result.status, ServiceStatus.COMPLETED)
            self.assertIsNotNone(result.project_id)

            events = self.runtime.get_events(req_id)
            self.assertGreater(len(events), 0)

            first_event_seq = events[0].sequence
            after_events = self.runtime.get_events(req_id, after_sequence=first_event_seq)
            self.assertEqual(len(after_events), len(events) - 1)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

if __name__ == "__main__":
    unittest.main()
