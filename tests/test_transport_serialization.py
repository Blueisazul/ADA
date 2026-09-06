"""
Unit tests for ADA Transport Layer Serialization (Phase 12.3)
"""

import unittest
from ada.service.contract import ServiceRequest, ServiceResponse, ServiceStatus
from ada.service.events import ServiceEvent, ServiceEventType
from ada.service.errors import ServiceError, ServiceErrorCategory
from ada.transport.serialization import (
    serialize_to_json,
    parse_json_body,
    transport_request_to_service_request,
    MAX_JSON_PAYLOAD_BYTES,
    MAX_OBJECTIVE_LENGTH,
)

class TestTransportSerialization(unittest.TestCase):
    def test_serialize_service_request(self):
        req = ServiceRequest(objective="Test Obj", workspace="C:\\temp", request_id="req-1")
        json_str = serialize_to_json(req)
        self.assertIn('"request_id": "req-1"', json_str)
        self.assertIn('"objective": "Test Obj"', json_str)

    def test_serialize_service_response(self):
        resp = ServiceResponse(
            request_id="req-1",
            project_id="proj-1",
            status=ServiceStatus.COMPLETED,
            success=True,
            objective="Test Obj",
            summary="Completed successfully"
        )
        json_str = serialize_to_json(resp)
        self.assertIn('"status": "COMPLETED"', json_str)
        self.assertIn('"success": true', json_str)

    def test_serialize_service_event(self):
        evt = ServiceEvent.create(
            request_id="req-1",
            sequence=1,
            event_type=ServiceEventType.REQUEST_ACCEPTED,
            payload={"info": "started"}
        )
        json_str = serialize_to_json(evt)
        self.assertIn('"event_type": "REQUEST_ACCEPTED"', json_str)
        self.assertIn('"sequence": 1', json_str)

    def test_parse_json_body_valid_and_invalid(self):
        valid = parse_json_body('{"key": "value"}')
        self.assertEqual(valid["key"], "value")

        with self.assertRaises(ValueError):
            parse_json_body("invalid json")

        with self.assertRaises(ValueError):
            parse_json_body('["list", "not", "dict"]')

    def test_transport_request_conversion_and_bounds(self):
        payload = {"objective": "Valid Obj", "workspace": "C:\\ws", "request_id": "req-conv"}
        sreq = transport_request_to_service_request(payload)
        self.assertEqual(sreq.objective, "Valid Obj")
        self.assertEqual(sreq.workspace, "C:\\ws")
        self.assertEqual(sreq.request_id, "req-conv")

        # Missing objective
        with self.assertRaises(ValueError):
            transport_request_to_service_request({"workspace": "C:\\ws"})

        # Oversized objective
        with self.assertRaises(ValueError):
            transport_request_to_service_request({"objective": "A" * (MAX_OBJECTIVE_LENGTH + 10), "workspace": "C:\\ws"})

if __name__ == "__main__":
    unittest.main()
