"""
End-to-End Integration Test for ADA Persistence & Restart Recovery (Phase 12.8)
"""

import unittest
import os
import tempfile
import shutil

from ada.persistence import SQLitePersistenceStore
from ada.service.runtime import ADAServiceRuntime
from ada.service.contract import ServiceStatus
from ada.transport.client import DirectTransportClient


class TestPersistenceE2EIntegration(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ada_pers_e2e_")
        self.workspace = os.path.join(self.temp_dir, "workspace")
        os.makedirs(self.workspace, exist_ok=True)
        self.db_path = os.path.join(self.temp_dir, "ada_e2e.db")

    def tearDown(self):
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_e2e_persistence_across_runtime_restart(self):
        """
        Submits request on runtime_1, waits for completion, shuts down runtime_1.
        Instantiates runtime_2 with the same database, verifies request, status, result, and events persist.
        """
        store1 = SQLitePersistenceStore(self.db_path)
        runtime1 = ADAServiceRuntime(persistence_store=store1)
        client1 = DirectTransportClient(runtime=runtime1, credential="dev-token-a")

        sub_res = client1.submit(
            objective="Build a durable python project",
            workspace=self.workspace,
            request_id="req-pers-e2e-100"
        )
        self.assertEqual(sub_res.get("status"), "ACCEPTED")

        # Stream events until terminal
        events1 = list(client1.stream_events("req-pers-e2e-100"))
        self.assertGreater(len(events1), 0)

        status1 = client1.get_status("req-pers-e2e-100")
        self.assertEqual(status1.get("status"), "COMPLETED")

        # Shutdown runtime 1
        runtime1.shutdown()
        store1.close()

        # Instantiate runtime 2 with the same database
        store2 = SQLitePersistenceStore(self.db_path)
        runtime2 = ADAServiceRuntime(persistence_store=store2)
        client2 = DirectTransportClient(runtime=runtime2, credential="dev-token-a")

        # Query request 2 from runtime 2
        status2 = client2.get_status("req-pers-e2e-100")
        self.assertEqual(status2.get("status"), "COMPLETED")

        res_obj = client2.get_result("req-pers-e2e-100")
        self.assertEqual(res_obj.get("status"), "COMPLETED")
        result_inner = res_obj.get("result", res_obj)
        self.assertTrue(result_inner.get("success"))

        events2_res = client2.get_events("req-pers-e2e-100")
        self.assertEqual(len(events2_res.get("events", [])), len(events1))

        # Check project persistence
        project_id = result_inner["project_id"]
        proj_loaded = store2.load_project(project_id)
        self.assertIsNotNone(proj_loaded)
        self.assertEqual(proj_loaded.project_id, project_id)

        runtime2.shutdown()
        store2.close()


if __name__ == "__main__":
    unittest.main()
