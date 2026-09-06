"""
Unit tests for ServiceEventStore and RuntimeEventSink (Phase 12.2)
"""

import unittest
import threading
from ada.service import ServiceEvent, ServiceEventType
from ada.service.event_store import ServiceEventStore, RuntimeEventSink

class TestServiceEventStore(unittest.TestCase):
    def setUp(self):
        self.event_store = ServiceEventStore()

    def test_append_and_get(self):
        evt1 = ServiceEvent.create(request_id="req-1", sequence=1, event_type=ServiceEventType.REQUEST_ACCEPTED, payload={"msg": "Accepted"})
        evt2 = ServiceEvent.create(request_id="req-1", sequence=2, event_type=ServiceEventType.PLAN_CREATED, payload={"msg": "Planned"})

        s1 = self.event_store.append(evt1)
        s2 = self.event_store.append(evt2)

        self.assertEqual(s1, 1)
        self.assertEqual(s2, 2)

        events = self.event_store.get_events("req-1")
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].sequence, 1)
        self.assertEqual(events[1].sequence, 2)

    def test_get_after_sequence(self):
        for i in range(1, 6):
            evt = ServiceEvent.create(request_id="req-seq", sequence=i, event_type=ServiceEventType.TASK_STARTED, payload={"task": i})
            self.event_store.append(evt)

        # get events after sequence 3
        after_3 = self.event_store.get_events_after("req-seq", 3)
        self.assertEqual(len(after_3), 2)
        self.assertEqual(after_3[0].sequence, 4)
        self.assertEqual(after_3[1].sequence, 5)

        # get events after sequence 0
        after_0 = self.event_store.get_events_after("req-seq", 0)
        self.assertEqual(len(after_0), 5)

        # get events after sequence 10
        after_10 = self.event_store.get_events_after("req-seq", 10)
        self.assertEqual(len(after_10), 0)

    def test_request_isolation(self):
        self.event_store.append(ServiceEvent.create(request_id="req-A", sequence=1, event_type=ServiceEventType.REQUEST_ACCEPTED))
        self.event_store.append(ServiceEvent.create(request_id="req-B", sequence=1, event_type=ServiceEventType.REQUEST_ACCEPTED))

        events_a = self.event_store.get_events("req-A")
        events_b = self.event_store.get_events("req-B")

        self.assertEqual(len(events_a), 1)
        self.assertEqual(len(events_b), 1)
        self.assertEqual(events_a[0].request_id, "req-A")
        self.assertEqual(events_b[0].request_id, "req-B")

    def test_runtime_event_sink(self):
        sink = RuntimeEventSink(self.event_store)
        sink.emit(ServiceEvent.create(request_id="req-sink", sequence=1, event_type=ServiceEventType.REQUEST_ACCEPTED))

        events = sink.get_events("req-sink")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_type, ServiceEventType.REQUEST_ACCEPTED)

    def test_thread_safety(self):
        errors = []

        def worker(idx):
            try:
                for j in range(10):
                    evt = ServiceEvent.create(request_id="req-concurrent", sequence=j, event_type=ServiceEventType.TASK_STARTED, payload={"worker": idx})
                    self.event_store.append(evt)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(errors), 0)
        all_events = self.event_store.get_events("req-concurrent")
        self.assertEqual(len(all_events), 100)
        sequences = [e.sequence for e in all_events]
        self.assertEqual(sequences, list(range(1, 101)))

if __name__ == "__main__":
    unittest.main()
