"""
ADA vNext — Service Runtime, Event Streaming & Transport Unit Tests
"""

import unittest
import tempfile
import os

from ada_vnext.persistence.store import SQLitePersistenceStore
from ada_vnext.service.runtime import ADAServiceRuntime
from ada_vnext.transport.client import DirectTransportClient

class TestVNextServiceTransport(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.temp_dir, "srv_test.db")
        self.store = SQLitePersistenceStore(self.db_path)
        self.runtime = ADAServiceRuntime(persistence_store=self.store)
        self.client = DirectTransportClient(runtime=self.runtime, credential="dev-token-a")

    def tearDown(self):
        self.runtime.shutdown()
        self.store.close()

    def test_full_pipeline_submit_events_and_result(self):
        sub_res = self.client.submit("Build software component", self.temp_dir, request_id="req-pipeline-1")
        self.assertEqual(sub_res.get("status"), "ACCEPTED")

        events = list(self.client.stream_events("req-pipeline-1"))
        self.assertGreater(len(events), 0)

        st = self.client.get_status("req-pipeline-1")
        self.assertEqual(st.get("status"), "COMPLETED")

        res_obj = self.client.get_result("req-pipeline-1")
        self.assertEqual(res_obj.get("status"), "COMPLETED")
        self.assertTrue(res_obj.get("result", {}).get("success"))

if __name__ == "__main__":
    unittest.main()
