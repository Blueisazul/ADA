"""
Unit Tests for ADA Developer CLI Interface (Phase 12.7)
"""

import unittest
import sys
import io
from unittest.mock import MagicMock, patch

from ada.interface.cli import (
    main, build_parser, format_event,
    EXIT_SUCCESS, EXIT_FAILURE, EXIT_INVALID_USAGE, EXIT_NOT_FOUND, EXIT_CANCELLED, EXIT_BLOCKED
)
from ada.service.events import ServiceEvent, ServiceEventType


class TestCLIRunner(unittest.TestCase):

    def test_version_flag_and_command(self):
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            code = main(["--version"])
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertIn("ADA CLI v0.2.0", buf.getvalue())

        buf = io.StringIO()
        with patch("sys.stdout", buf):
            code = main(["version"])
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertIn("ADA CLI v0.2.0", buf.getvalue())

    def test_parser_no_command_shows_help(self):
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            code = main([])
        self.assertEqual(code, EXIT_INVALID_USAGE)

    def test_format_event(self):
        evt1 = ServiceEvent.create(request_id="req1", sequence=1, event_type=ServiceEventType.REQUEST_ACCEPTED)
        self.assertIn("Request accepted", format_event(evt1))

        evt2 = ServiceEvent.create(request_id="req1", sequence=2, event_type=ServiceEventType.TASK_STARTED, task_id="t1", payload={"title": "Test Task"})
        self.assertIn("Task started: t1 - Test Task", format_event(evt2))

        evt3 = ServiceEvent.create(request_id="req1", sequence=3, event_type=ServiceEventType.TASK_COMPLETED, task_id="t1", payload={"duration_ms": 150})
        self.assertIn("Task completed: t1 (150ms)", format_event(evt3))

    def test_cmd_status_success(self):
        mock_client = MagicMock()
        mock_client.get_status.return_value = {
            "request_id": "req-123",
            "status": "RUNNING",
            "workspace": r"C:\AI-Agent\workspace",
            "owner_principal_id": "dev-principal-a",
            "cancellation_requested": False,
        }

        buf = io.StringIO()
        with patch("sys.stdout", buf), patch("ada.interface.cli.create_cli_client", return_value=mock_client):
            code = main(["status", "req-123"])
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertIn("req-123", buf.getvalue())
        self.assertIn("RUNNING", buf.getvalue())

    def test_cmd_events_success(self):
        mock_client = MagicMock()
        mock_client.get_events.return_value = {
            "request_id": "req-123",
            "events": [
                {
                    "request_id": "req-123",
                    "sequence": 1,
                    "event_type": "REQUEST_ACCEPTED",
                    "timestamp": "2026-09-06T12:00:00Z",
                }
            ]
        }

        buf = io.StringIO()
        with patch("sys.stdout", buf), patch("ada.interface.cli.create_cli_client", return_value=mock_client):
            code = main(["events", "req-123"])
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertIn("[SEQ 1] Request accepted", buf.getvalue())

    def test_cmd_cancel_success(self):
        mock_client = MagicMock()
        mock_client.cancel.return_value = {"request_id": "req-123", "cancellation_requested": True}

        buf = io.StringIO()
        with patch("sys.stdout", buf), patch("ada.interface.cli.create_cli_client", return_value=mock_client):
            code = main(["cancel", "req-123"])
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertIn("Cancellation requested for request 'req-123'", buf.getvalue())


if __name__ == "__main__":
    unittest.main()

