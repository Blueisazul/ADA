"""
Unit tests for ServiceEvents and ServiceEventType (Phase 12.1 / 12.2.1)
"""

import unittest
from ada.service.events import ServiceEvent, ServiceEventType, InMemoryEventSink

class TestServiceEvents(unittest.TestCase):
    def test_01_event_creation_and_defaults(self):
        evt = ServiceEvent.create(
            request_id="req-100",
            sequence=1,
            event_type=ServiceEventType.REQUEST_ACCEPTED,
            payload={"info": "accepted"}
        )
        self.assertEqual(evt.request_id, "req-100")
        self.assertEqual(evt.sequence, 1)
        self.assertEqual(evt.event_type, ServiceEventType.REQUEST_ACCEPTED)
        self.assertIsNotNone(evt.event_id)
        self.assertIsNotNone(evt.timestamp)

    def test_02_event_serialization_roundtrip(self):
        evt = ServiceEvent.create(
            request_id="req-101",
            sequence=2,
            event_type=ServiceEventType.REQUEST_CANCEL_REQUESTED,
            payload={"reason": "User requested cancel"}
        )
        d = evt.to_dict()
        self.assertEqual(d["event_type"], "REQUEST_CANCEL_REQUESTED")
        self.assertEqual(d["payload"]["reason"], "User requested cancel")

    def test_03_in_memory_event_sink(self):
        sink = InMemoryEventSink()
        evt = ServiceEvent.create(
            request_id="req-102",
            sequence=1,
            event_type=ServiceEventType.REQUEST_CANCELLED
        )
        sink.emit(evt)
        self.assertEqual(len(sink.events), 1)
        self.assertEqual(sink.events[0].event_type, ServiceEventType.REQUEST_CANCELLED)

if __name__ == "__main__":
    unittest.main()
