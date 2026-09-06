"""
ADA vNext — End-to-End Autonomous Self-Build Integration Test
"""

import unittest
import tempfile
import sys
import os
import shutil

from ada_vnext.persistence.store import SQLitePersistenceStore
from ada_vnext.service.runtime import ADAServiceRuntime
from ada_vnext.transport.client import DirectTransportClient
from ada_vnext.verification.engine import VerificationSpec, FileExistsCheck, FileContainsCheck, CommandCheck

class TestVNextE2EIntegration(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="vnext_e2e_")
        self.workspace = os.path.join(self.temp_dir, "workspace")
        os.makedirs(self.workspace, exist_ok=True)
        self.db_path = os.path.join(self.temp_dir, "vnext_e2e.db")

    def tearDown(self):
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_e2e_autonomous_build_and_restart_recovery(self):
        # 1. Instantiate Runtime 1
        store1 = SQLitePersistenceStore(self.db_path)
        runtime1 = ADAServiceRuntime(persistence_store=store1)
        client1 = DirectTransportClient(runtime=runtime1, credential="dev-token-a")

        req_id = "req-vnext-e2e-100"

        # Create builder scripts inside workspace
        with open(os.path.join(self.workspace, "make_module.py"), "w", encoding="utf-8") as f:
            f.write("with open('calculator.py', 'w') as f:\n    f.write('def add(a, b): return a + b\\n')\n")

        test_file_content = """import unittest
from calculator import add
class TestCalc(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(2, 3), 5)
if __name__ == '__main__':
    unittest.main()
"""
        with open(os.path.join(self.workspace, "make_test.py"), "w", encoding="utf-8") as f:
            f.write(f"with open('test_calculator.py', 'w') as f:\n    f.write({repr(test_file_content)})\n")

        v_spec = VerificationSpec([
            FileExistsCheck("calculator.py"),
            FileExistsCheck("test_calculator.py"),
            FileContainsCheck("calculator.py", "def add"),
            CommandCheck(["python", "-m", "unittest", "test_calculator.py"]),
        ])

        options = {
            "task_commands": {
                "task_backend": ["python", "make_module.py"],
                "task_testing": ["python", "make_test.py"],
            },
            "verification_specs": {
                "task_testing": v_spec,
            }
        }

        sub_res = client1.submit(
            objective="Develop a Python Calculator Module with unit tests",
            workspace=self.workspace,
            request_id=req_id,
            options=options
        )
        self.assertEqual(sub_res.get("status"), "ACCEPTED")

        events1 = list(client1.stream_events(req_id))
        self.assertGreater(len(events1), 0)

        st1 = client1.get_status(req_id)
        self.assertEqual(st1.get("status"), "COMPLETED")

        # Shutdown Runtime 1
        runtime1.shutdown(wait=True)
        store1.close()

        # 2. Instantiate Runtime 2 with same database to verify persistence
        store2 = SQLitePersistenceStore(self.db_path)
        runtime2 = ADAServiceRuntime(persistence_store=store2)
        client2 = DirectTransportClient(runtime=runtime2, credential="dev-token-a")

        st2 = client2.get_status(req_id)
        self.assertEqual(st2.get("status"), "COMPLETED")

        events2_res = client2.get_events(req_id)
        self.assertEqual(events2_res.get("count"), len(events1))

        res2_obj = client2.get_result(req_id)
        self.assertTrue(res2_obj.get("result", {}).get("success"))

        runtime2.shutdown(wait=True)
        store2.close()

if __name__ == "__main__":
    unittest.main()
