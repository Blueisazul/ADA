"""
Unit Tests for CLI Error Handling and Edge Cases (Phase 12.7)
"""

import unittest
import sys
import io
from unittest.mock import MagicMock, patch

from ada.interface.cli import (
    main,
    EXIT_FAILURE, EXIT_INVALID_USAGE, EXIT_NOT_FOUND, EXIT_CANCELLED, EXIT_BLOCKED, EXIT_SUCCESS
)


class TestCLIErrorHandling(unittest.TestCase):

    def test_empty_objective(self):
        err_buf = io.StringIO()
        with patch("sys.stderr", err_buf):
            code = main(["run", "  "])
        self.assertEqual(code, EXIT_INVALID_USAGE)
        self.assertIn("Objective cannot be empty", err_buf.getvalue())

    def test_nonexistent_workspace(self):
        err_buf = io.StringIO()
        with patch("sys.stderr", err_buf):
            code = main(["run", "Build app", "-w", r"C:\nonexistent_workspace_12345"])
        self.assertEqual(code, EXIT_INVALID_USAGE)
        self.assertIn("does not exist", err_buf.getvalue())

    def test_status_not_found(self):
        mock_client = MagicMock()
        mock_client.get_status.return_value = {
            "error": {"code": "REQUEST_NOT_FOUND", "message": "Request 'unknown' not found."}
        }

        err_buf = io.StringIO()
        with patch("sys.stderr", err_buf), patch("ada.interface.cli.create_cli_client", return_value=mock_client):
            code = main(["status", "unknown"])
        self.assertEqual(code, EXIT_NOT_FOUND)
        self.assertIn("REQUEST_NOT_FOUND", err_buf.getvalue())

    def test_result_pending(self):
        mock_client = MagicMock()
        mock_client.get_result.return_value = {"status": "RUNNING", "success": False}

        buf = io.StringIO()
        with patch("sys.stdout", buf), patch("ada.interface.cli.create_cli_client", return_value=mock_client):
            code = main(["result", "req-active"])
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertIn("currently active", buf.getvalue())

    def test_result_failed_exit_code(self):
        mock_client = MagicMock()
        mock_client.get_result.return_value = {"status": "FAILED", "success": False, "error": "Execution exception"}

        buf = io.StringIO()
        with patch("sys.stdout", buf), patch("ada.interface.cli.create_cli_client", return_value=mock_client):
            code = main(["result", "req-failed"])
        self.assertEqual(code, EXIT_FAILURE)
        self.assertIn("Status:      FAILED", buf.getvalue())

    def test_result_cancelled_exit_code(self):
        mock_client = MagicMock()
        mock_client.get_result.return_value = {"status": "CANCELLED", "success": False}

        buf = io.StringIO()
        with patch("sys.stdout", buf), patch("ada.interface.cli.create_cli_client", return_value=mock_client):
            code = main(["result", "req-canc"])
        self.assertEqual(code, EXIT_CANCELLED)

    def test_result_blocked_exit_code(self):
        mock_client = MagicMock()
        mock_client.get_result.return_value = {"status": "BLOCKED", "success": False}

        buf = io.StringIO()
        with patch("sys.stdout", buf), patch("ada.interface.cli.create_cli_client", return_value=mock_client):
            code = main(["result", "req-blocked"])
        self.assertEqual(code, EXIT_BLOCKED)


if __name__ == "__main__":
    unittest.main()
