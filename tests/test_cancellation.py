"""
Unit tests for CancellationSignal (Phase 12.6)
"""

import unittest
import threading
import time
from ada.service.cancellation import CancellationSignal

class TestCancellationSignal(unittest.TestCase):

    def test_cancellation_signal_initial_state(self):
        sig = CancellationSignal()
        self.assertFalse(sig.is_requested())

    def test_cancellation_signal_request_fires_callbacks(self):
        sig = CancellationSignal()
        called = []

        def _cb():
            called.append(True)

        sig.register_callback(_cb)
        self.assertFalse(sig.is_requested())
        self.assertEqual(len(called), 0)

        res = sig.request()
        self.assertTrue(res)
        self.assertTrue(sig.is_requested())
        self.assertEqual(len(called), 1)

        # Idempotent second request returns False
        res2 = sig.request()
        self.assertFalse(res2)
        self.assertEqual(len(called), 1)

    def test_callback_registered_after_request_runs_immediately(self):
        sig = CancellationSignal()
        sig.request()

        called = []
        sig.register_callback(lambda: called.append(True))
        self.assertEqual(len(called), 1)

    def test_cancellation_signal_wait(self):
        sig = CancellationSignal()

        def _worker():
            time.sleep(0.1)
            sig.request()

        t = threading.Thread(target=_worker)
        t.start()

        res = sig.wait(timeout=2.0)
        t.join()
        self.assertTrue(res)
        self.assertTrue(sig.is_requested())

if __name__ == "__main__":
    unittest.main()
