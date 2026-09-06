"""
Unit tests for ADA Transport Layer Errors (Phase 12.3)
"""

import unittest
from ada.transport.errors import TransportError, TransportErrorCode

class TestTransportErrors(unittest.TestCase):
    def test_transport_error_creation(self):
        err = TransportError(
            code=TransportErrorCode.INVALID_REQUEST,
            message="Invalid parameter provided.",
            status_code=400,
            details={"field": "objective"}
        )
        self.assertEqual(err.code, TransportErrorCode.INVALID_REQUEST)
        self.assertEqual(err.status_code, 400)
        
        d = err.to_dict()
        self.assertIn("error", d)
        self.assertEqual(d["error"]["code"], TransportErrorCode.INVALID_REQUEST)
        self.assertEqual(d["error"]["details"]["field"], "objective")

if __name__ == "__main__":
    unittest.main()
