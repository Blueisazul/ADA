"""
Unit tests for Protocol-Agnostic EventStreamGenerator (Phase 12.4)
"""

import unittest
import tempfile
import shutil
import time
from ada.service.contract import ServiceRequest, ServiceResponse, ServiceStatus
from ada.service.events import ServiceEvent, ServiceEventType
from ada.service.runtime import ADAServiceRuntime
from ada.transport.stream import EventStreamGenerator
from ada.transport.errors import TransportError

class TestEventStreamGenerator(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ada_stream_test_")
        self.runtime = ADAServiceRuntime(max_workers=2)

    def tearDown(self):
        self.runtime.shutdown(wait=True)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_monotonic_sequence_and_stream_consumption(self):
        req = ServiceRequest(objective="Stream Test 1", workspace=self.temp_dir, request_id="req-stream-1")
        self.runtime.submit(req)

        generator = EventStreamGenerator(self.runtime, "req-stream-1", poll_interval=0.05)
        events = list(generator.stream_events())

        self.assertGreater(len(events), 0)
        sequences = [e.sequence for e in events]
        self.assertEqual(sequences, list(range(1, len(events) + 1)))

    def test_after_sequence_resumption(self):
        req = ServiceRequest(objective="Stream Test 2", workspace=self.temp_dir, request_id="req-stream-2")
        self.runtime.submit(req)

        # Fetch first batch of events
        start = time.time()
        while self.runtime.get_status("req-stream-2") not in (ServiceStatus.COMPLETED, ServiceStatus.FAILED) and (time.time() - start) < 5:
            time.sleep(0.05)

        all_events = self.runtime.get_events("req-stream-2")
        self.assertGreater(len(all_events), 1)

        # Stream resuming after sequence 1
        resumed_gen = EventStreamGenerator(self.runtime, "req-stream-2", after_sequence=1, poll_interval=0.05)
        resumed_events = list(resumed_gen.stream_events())

        self.assertEqual(len(resumed_events), len(all_events) - 1)
        self.assertEqual(resumed_events[0].sequence, 2)

    def test_sse_formatted_output(self):
        req = ServiceRequest(objective="SSE Formatting Test", workspace=self.temp_dir, request_id="req-sse-1")
        self.runtime.submit(req)

        generator = EventStreamGenerator(self.runtime, "req-sse-1", poll_interval=0.05)
        sse_frames = list(generator.stream_sse_formatted())

        self.assertGreater(len(sse_frames), 0)
        self.assertTrue(sse_frames[0].startswith("event: service_event\n"))
        self.assertIn("id: 1\n", sse_frames[0])
        self.assertIn("data: {", sse_frames[0])

    def test_stream_nonexistent_request_raises_error(self):
        generator = EventStreamGenerator(self.runtime, "nonexistent-id")
        with self.assertRaises(TransportError):
            list(generator.stream_events())

if __name__ == "__main__":
    unittest.main()
