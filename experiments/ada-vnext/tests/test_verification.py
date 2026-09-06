"""
ADA vNext — Verification Engine Unit Tests
"""

import unittest
import tempfile
import sys
import os

from ada_vnext.core.models import Project, TaskStatus
from ada_vnext.verification.engine import (
    VerificationEngine, VerificationSpec, FileExistsCheck, FileContainsCheck, CommandCheck, VerificationStatus
)

class TestVNextVerification(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.project = Project("Verif Proj", workspace=self.temp_dir)
        self.engine = VerificationEngine()
        self.task = self.project.add_task("Verif Task")

        # Create sample file
        self.sample_file = os.path.join(self.temp_dir, "output.py")
        with open(self.sample_file, "w", encoding="utf-8") as f:
            f.write("# OK: Generated Code\ndef main(): pass\n")

    def test_verification_checks_pass(self):
        spec = VerificationSpec([
            FileExistsCheck("output.py"),
            FileContainsCheck("output.py", "Generated Code"),
            CommandCheck(["python", "-m", "pip", "--version"]),
        ])
        res = self.engine.verify(self.project, self.task, spec=spec)
        self.assertTrue(res.passed)
        self.assertEqual(res.status, VerificationStatus.PASSED)

    def test_verification_check_fails(self):
        spec = VerificationSpec([
            FileExistsCheck("missing.py"),
        ])
        res = self.engine.verify(self.project, self.task, spec=spec)
        self.assertFalse(res.passed)
        self.assertEqual(res.status, VerificationStatus.FAILED)

if __name__ == "__main__":
    unittest.main()
