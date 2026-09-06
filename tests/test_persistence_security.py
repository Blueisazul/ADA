"""
Security Boundary Tests for ADA Persistence (Phase 12.8)
"""

import unittest
import ast
import os
import tempfile
import shutil

from ada.persistence import SQLitePersistenceStore
from ada.service.contract import ServiceRequest


class TestPersistenceSecurity(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ada_pers_sec_")
        self.db_path = os.path.join(self.temp_dir, "ada_sec.db")
        self.store = SQLitePersistenceStore(self.db_path)

    def tearDown(self):
        if hasattr(self, "store") and self.store:
            self.store.close()
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_owner_preservation(self):
        req = ServiceRequest.create(objective="Owner Test", workspace=self.temp_dir, request_id="req-owner-1")
        self.store.save_request(req, owner_principal_id="principal-alice")

        loaded = self.store.load_request("req-owner-1")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.owner_principal_id, "principal-alice")

    def test_no_forbidden_primitives_in_persistence_package(self):
        """AST check verifying persistence module contains no subprocess or shell calls."""
        pers_sqlite_path = r"C:\AI-Agent\ada\persistence\sqlite.py"
        with open(pers_sqlite_path, "r", encoding="utf-8") as f:
            code = f.read()
        tree = ast.parse(code, filename="sqlite.py")

        forbidden_names = {"subprocess", "system", "popen", "kill", "TerminateProcess", "exec", "eval"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name, forbidden_names)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    self.assertNotIn(node.module, forbidden_names)
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, forbidden_names)


if __name__ == "__main__":
    unittest.main()
