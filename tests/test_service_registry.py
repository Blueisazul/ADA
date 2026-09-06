"""
Unit tests for ServiceRequestRegistry (Phase 12.2)
"""

import unittest
import threading
from ada.service import ServiceRequest, ServiceResponse, ServiceStatus
from ada.service.registry import ServiceRequestRegistry

class TestServiceRequestRegistry(unittest.TestCase):
    def setUp(self):
        self.registry = ServiceRequestRegistry()

    def test_register_and_lookup(self):
        req = ServiceRequest(objective="Test objective", workspace="C:\\temp", request_id="req-1")
        is_new, registered_req = self.registry.register(req)
        self.assertTrue(is_new)
        self.assertEqual(registered_req.request_id, "req-1")
        self.assertEqual(self.registry.get_status("req-1"), ServiceStatus.ACCEPTED)

        # Lookup
        found = self.registry.get_request("req-1")
        self.assertIsNotNone(found)
        self.assertEqual(found.objective, "Test objective")

        # Get status
        status = self.registry.get_status("req-1")
        self.assertEqual(status, ServiceStatus.ACCEPTED)

    def test_duplicate_request_id(self):
        req1 = ServiceRequest(objective="First objective", workspace="C:\\temp", request_id="req-dup")
        is_new1, registered_req1 = self.registry.register(req1)
        self.assertTrue(is_new1)

        req2 = ServiceRequest(objective="Second objective", workspace="C:\\temp", request_id="req-dup")
        is_new2, registered_req2 = self.registry.register(req2)
        self.assertFalse(is_new2)
        self.assertEqual(registered_req2.objective, "First objective")

    def test_status_and_result_storage(self):
        req = ServiceRequest(objective="Status test", workspace="C:\\temp", request_id="req-2")
        self.registry.register(req)

        # Update status
        updated = self.registry.update_status("req-2", ServiceStatus.RUNNING)
        self.assertTrue(updated)
        self.assertEqual(self.registry.get_status("req-2"), ServiceStatus.RUNNING)

        # Result before completion
        self.assertIsNone(self.registry.get_result("req-2"))

        # Store result
        resp = ServiceResponse(
            request_id="req-2",
            project_id="proj-1",
            status=ServiceStatus.COMPLETED,
            success=True,
            objective="Status test",
            summary="Done"
        )
        self.registry.set_result("req-2", resp)
        self.assertEqual(self.registry.get_result("req-2").summary, "Done")
        self.assertEqual(self.registry.get_status("req-2"), ServiceStatus.COMPLETED)

    def test_thread_safe_access(self):
        errors = []

        def worker(idx):
            try:
                req = ServiceRequest(objective=f"Worker {idx}", workspace="C:\\temp", request_id=f"req-thread-{idx % 5}")
                self.registry.register(req)
                self.registry.update_status(f"req-thread-{idx % 5}", ServiceStatus.RUNNING)
                self.registry.get_status(f"req-thread-{idx % 5}")
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(errors), 0)

if __name__ == "__main__":
    unittest.main()
