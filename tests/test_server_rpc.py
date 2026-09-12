import io
from io import StringIO
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from ada.events.models import Event
from ada.events.stream import EventStream
from ada.events.types import EventType
from ada.server import ADAServer, BoundedLineReader, MAX_PAYLOAD_BYTES, serve_forever
from ada.tools.approvals import ApprovalManager, ApprovalState, PendingApprovalStore


class TestADAServerRPC(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp_dir.name).resolve()

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _run_server_with_inputs(self, input_lines: list[str], server: ADAServer = None) -> tuple[list[dict], str]:
        in_str = "\n".join(input_lines) + "\n"
        in_stream = StringIO(in_str)
        out_stream = StringIO()
        err_stream = StringIO()

        import sys
        old_stderr = sys.stderr
        sys.stderr = err_stream

        try:
            serve_forever(server=server, in_stream=in_stream, out_stream=out_stream)
        finally:
            sys.stderr = old_stderr

        out_lines = [line.strip() for line in out_stream.getvalue().splitlines() if line.strip()]
        responses = []
        for line in out_lines:
            responses.append(json.loads(line))

        return responses, err_stream.getvalue()

    def test_protocol_initialize_and_lifecycle(self) -> None:
        lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"workspace_root": str(self.workspace)}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "start_session", "params": {"session_id": "s1", "mode": "CODE"}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "set_session_mode", "params": {"session_id": "s1", "mode": "ASK"}}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "close_session", "params": {"session_id": "s1"}}),
            json.dumps({"jsonrpc": "2.0", "id": 5, "method": "shutdown"}),
        ]
        all_messages, err_out = self._run_server_with_inputs(lines)

        rpc_responses = [m for m in all_messages if "id" in m and m.get("id") is not None]
        notifications = [m for m in all_messages if m.get("method") == "event"]

        self.assertEqual(len(rpc_responses), 5)
        self.assertGreaterEqual(len(notifications), 2)  # session_started and state_change

        # 1. initialize
        self.assertEqual(rpc_responses[0]["id"], 1)
        self.assertEqual(rpc_responses[0]["result"]["protocol_version"], "2.0")
        self.assertEqual(rpc_responses[0]["result"]["workspace"], str(self.workspace))

        # 2. start_session
        self.assertEqual(rpc_responses[1]["id"], 2)
        self.assertEqual(rpc_responses[1]["result"]["session_id"], "s1")
        self.assertEqual(rpc_responses[1]["result"]["active_mode"], "CODE")

        # 3. set_session_mode
        self.assertEqual(rpc_responses[2]["id"], 3)
        self.assertEqual(rpc_responses[2]["result"]["active_mode"], "ASK")

        # 4. close_session
        self.assertEqual(rpc_responses[3]["id"], 4)
        self.assertTrue(rpc_responses[3]["result"]["closed"])

        # 5. shutdown
        self.assertEqual(rpc_responses[4]["id"], 5)
        self.assertEqual(rpc_responses[4]["result"]["status"], "shutdown")

    def test_protocol_invalid_json(self) -> None:
        lines = ["{invalid json format", ""]
        responses, err_out = self._run_server_with_inputs(lines)
        self.assertEqual(len(responses), 1)
        self.assertEqual(responses[0]["error"]["code"], -32700)
        self.assertIn("Parse error", responses[0]["error"]["message"])

    def test_protocol_missing_jsonrpc_version(self) -> None:
        lines = [json.dumps({"id": 1, "method": "initialize"})]
        responses, err_out = self._run_server_with_inputs(lines)
        self.assertEqual(len(responses), 1)
        self.assertEqual(responses[0]["error"]["code"], -32600)

    def test_protocol_unknown_method(self) -> None:
        lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"workspace_root": str(self.workspace)}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "non_existent_method"}),
        ]
        responses, err_out = self._run_server_with_inputs(lines)
        rpc_responses = [r for r in responses if "id" in r and r.get("id") is not None]
        self.assertEqual(len(rpc_responses), 2)
        self.assertEqual(rpc_responses[1]["error"]["code"], -32601)

    def test_protocol_invalid_params(self) -> None:
        lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": "not_a_dict"}),
        ]
        responses, err_out = self._run_server_with_inputs(lines)
        self.assertEqual(len(responses), 1)
        self.assertEqual(responses[0]["error"]["code"], -32602)

    def test_protocol_uninitialized_request_fails(self) -> None:
        lines = [json.dumps({"jsonrpc": "2.0", "id": 1, "method": "start_session", "params": {"mode": "CODE"}})]
        responses, err_out = self._run_server_with_inputs(lines)
        self.assertEqual(len(responses), 1)
        self.assertEqual(responses[0]["error"]["code"], -32600)
        self.assertIn("Server not initialized", responses[0]["error"]["message"])

    def test_protocol_workspace_change_rejected(self) -> None:
        other_dir = tempfile.TemporaryDirectory()
        try:
            lines = [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"workspace_root": str(self.workspace)}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"workspace_root": str(Path(other_dir.name).resolve())}}),
            ]
            responses, err_out = self._run_server_with_inputs(lines)
            rpc_responses = [r for r in responses if "id" in r and r.get("id") is not None]
            self.assertEqual(len(rpc_responses), 2)
            self.assertEqual(rpc_responses[1]["error"]["code"], -32602)
            self.assertIn("already initialized", rpc_responses[1]["error"]["message"])
        finally:
            other_dir.cleanup()

    def test_protocol_non_existent_workspace_rejected(self) -> None:
        bad_path = str(self.workspace / "non_existent_subdir_xyz")
        lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"workspace_root": bad_path}}),
        ]
        responses, err_out = self._run_server_with_inputs(lines)
        self.assertEqual(len(responses), 1)
        self.assertEqual(responses[0]["error"]["code"], -32602)

    # --- F2: BOUNDED INPUT MEMORY SAFETY TESTS ---

    def test_bounded_reader_exact_limit(self) -> None:
        # Exactly 10 bytes with newline
        stream = io.BytesIO(b"0123456789\n")
        reader = BoundedLineReader(stream, max_bytes=10, chunk_size=4)
        line, is_oversized = reader.read_line()
        self.assertFalse(is_oversized)
        self.assertEqual(line, "0123456789")

    def test_bounded_reader_limit_plus_one(self) -> None:
        # 11 bytes with max_bytes=10 -> rejected and marked oversized
        stream = io.BytesIO(b"0123456789A\n")
        reader = BoundedLineReader(stream, max_bytes=10, chunk_size=4)
        line, is_oversized = reader.read_line()
        self.assertTrue(is_oversized)
        self.assertIsNone(line)

    def test_bounded_reader_several_mb(self) -> None:
        # Several MB valid line (e.g. 2 MB)
        size_2mb = 2 * 1024 * 1024
        payload = b"A" * size_2mb + b"\n"
        stream = io.BytesIO(payload)
        reader = BoundedLineReader(stream, max_bytes=MAX_PAYLOAD_BYTES, chunk_size=65536)
        line, is_oversized = reader.read_line()
        self.assertFalse(is_oversized)
        self.assertEqual(len(line), size_2mb)

    def test_bounded_reader_10mb_without_newline(self) -> None:
        # Stream has > 10 MB without newline, then EOF
        size_over = MAX_PAYLOAD_BYTES + 500
        stream = io.BytesIO(b"X" * size_over)
        reader = BoundedLineReader(stream, max_bytes=MAX_PAYLOAD_BYTES, chunk_size=65536)
        line, is_oversized = reader.read_line()
        self.assertTrue(is_oversized)
        self.assertIsNone(line)

    def test_bounded_reader_greater_than_10mb_with_newline(self) -> None:
        # Stream has 10 MB + 100 bytes with newline at the end
        size_over = MAX_PAYLOAD_BYTES + 100
        stream = io.BytesIO(b"Y" * size_over + b"\n")
        reader = BoundedLineReader(stream, max_bytes=MAX_PAYLOAD_BYTES, chunk_size=65536)
        line, is_oversized = reader.read_line()
        self.assertTrue(is_oversized)
        self.assertIsNone(line)

    def test_bounded_reader_valid_message_after_rejected(self) -> None:
        # Oversized line followed immediately by a valid line
        valid_msg = '{"jsonrpc": "2.0", "id": 1, "method": "test"}'
        oversized = "Z" * 25
        stream = io.BytesIO((oversized + "\n" + valid_msg + "\n").encode("utf-8"))
        reader = BoundedLineReader(stream, max_bytes=10, chunk_size=4)

        # First line rejected
        line1, over1 = reader.read_line()
        self.assertTrue(over1)
        self.assertIsNone(line1)

        # Second line accepted (with reader allowing up to 100 bytes)
        reader.max_bytes = 100
        line2, over2 = reader.read_line()
        self.assertFalse(over2)
        self.assertEqual(line2, valid_msg)

    def test_server_rejects_oversized_payload_and_processes_next(self) -> None:
        huge_str = "x" * (MAX_PAYLOAD_BYTES + 50)
        valid_req = json.dumps({"jsonrpc": "2.0", "id": 100, "method": "initialize", "params": {"workspace_root": str(self.workspace)}})
        lines = [huge_str, valid_req]
        responses, err_out = self._run_server_with_inputs(lines)

        self.assertEqual(len(responses), 2)
        # 1. First response is error for oversized message
        self.assertEqual(responses[0]["error"]["code"], -32600)
        self.assertIn("exceeds 10 MB", responses[0]["error"]["message"])

        # 2. Second response is valid initialize result
        self.assertEqual(responses[1]["id"], 100)
        self.assertEqual(responses[1]["result"]["protocol_version"], "2.0")

    # --- F3: SINGLE APPROVAL AUTHORITY TESTS ---

    def test_single_approval_authority_wiring(self) -> None:
        store = PendingApprovalStore()
        manager = ApprovalManager(store=store)

        # Verify ApprovalManager has NO independent storage and delegates solely to store
        self.assertIs(manager.store, store)
        self.assertEqual(store.get_pending_count(), 0)

        # In a separate thread, manager.request() creates approval in store
        req_thread_res = []
        def req_worker():
            res = manager.request("apply_patch", {"path": "test.txt"}, session_id="s1")
            req_thread_res.append(res)

        t = threading.Thread(target=req_worker)
        t.start()
        time.sleep(0.1)

        self.assertEqual(store.get_pending_count(), 1)
        req_id = list(store._pending.keys())[0]

        # Resolve via sole authority (store)
        self.assertTrue(store.resolve_approval(req_id, True))
        t.join(timeout=2.0)

        self.assertEqual(len(req_thread_res), 1)
        self.assertTrue(req_thread_res[0])
        self.assertEqual(store.get_pending_count(), 0)

    # --- F4: EVENTSTREAM THREAD SAFETY TESTS ---

    def test_event_stream_thread_safety(self) -> None:
        stream = EventStream()
        received_counts: dict[str, int] = {}
        counts_lock = threading.Lock()

        def make_subscriber(name: str):
            def callback(event: Event) -> None:
                with counts_lock:
                    received_counts[name] = received_counts.get(name, 0) + 1
            return callback

        handles = []
        # Subscribe 10 subscribers
        for i in range(10):
            handles.append(stream.subscribe(make_subscriber(f"sub_{i}")))

        # Concurrently publish 50 events from 5 threads
        num_threads = 5
        events_per_thread = 20

        def publisher_worker(worker_id: int):
            for j in range(events_per_thread):
                evt = Event.create(
                    session_id="thread_test",
                    event_type=EventType.STATE_CHANGE,
                    payload={"worker": worker_id, "seq": j},
                )
                stream.publish(evt)

        threads = [threading.Thread(target=publisher_worker, args=(k,)) for k in range(num_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        total_expected = num_threads * events_per_thread
        for i in range(10):
            self.assertEqual(received_counts.get(f"sub_{i}"), total_expected)

        # Unsubscribe half and verify no errors or deadlocks
        for h in handles[:5]:
            stream.unsubscribe(h)

        stream.publish(Event.create(session_id="thread_test", event_type=EventType.STATE_CHANGE, payload={}))
        for i in range(5):
            self.assertEqual(received_counts.get(f"sub_{i}"), total_expected)
        for i in range(5, 10):
            self.assertEqual(received_counts.get(f"sub_{i}"), total_expected + 1)

    # --- F5: STDOUT CONCURRENT SERIALIZATION TESTS ---

    def test_stdout_concurrent_serialization(self) -> None:
        out_stream = StringIO()
        server = ADAServer(out_stream=out_stream)

        num_threads = 8
        messages_per_thread = 25

        def writer_worker(w_id: int):
            for i in range(messages_per_thread):
                payload = {
                    "jsonrpc": "2.0",
                    "id": f"w_{w_id}_{i}",
                    "result": {"worker": w_id, "data": "X" * 500},
                }
                server._send_json(payload)

        threads = [threading.Thread(target=writer_worker, args=(w,)) for w in range(num_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        raw_output = out_stream.getvalue()
        lines = [l.strip() for l in raw_output.splitlines() if l.strip()]

        self.assertEqual(len(lines), num_threads * messages_per_thread)
        # Verify EVERY line is uncorrupted, valid JSON
        for line in lines:
            parsed = json.loads(line)
            self.assertEqual(parsed.get("jsonrpc"), "2.0")
            self.assertTrue("id" in parsed)

    # --- F6: SESSION ID IN APPROVAL TESTS ---

    def test_approval_session_isolation(self) -> None:
        store = PendingApprovalStore()

        t_res = []
        def worker():
            res = store.request_approval("apply_patch", {"path": "safe.txt"}, session_id="session_A", timeout=5.0)
            t_res.append(res)

        t = threading.Thread(target=worker)
        t.start()
        time.sleep(0.1)

        req_id = list(store._pending.keys())[0]

        # 1. Attempt resolve with wrong session -> rejected (False)
        self.assertFalse(store.resolve_approval(req_id, True, session_id="session_B"))
        self.assertEqual(store.get_pending_count(), 1)

        # 2. Attempt resolve with correct session -> accepted (True)
        self.assertTrue(store.resolve_approval(req_id, True, session_id="session_A"))
        t.join(timeout=2.0)
        self.assertTrue(t_res[0])

    def test_approval_cancel_session_isolation(self) -> None:
        """
        F-NEW-2 Mandatory Test:
        Demonstrates that expiring/cancelling session A only expires approval A,
        while approval B belonging to session B remains PENDING and resolvable.
        """
        store = PendingApprovalStore()

        res_a = []
        res_b = []

        def worker_a():
            r = store.request_approval("tool_A", {"path": "a.txt"}, session_id="session_A", timeout=5.0)
            res_a.append(r)

        def worker_b():
            r = store.request_approval("tool_B", {"path": "b.txt"}, session_id="session_B", timeout=5.0)
            res_b.append(r)

        t_a = threading.Thread(target=worker_a)
        t_b = threading.Thread(target=worker_b)
        t_a.start()
        t_b.start()

        # Wait until both are registered
        for _ in range(50):
            if store.get_pending_count() == 2:
                break
            time.sleep(0.02)

        self.assertEqual(store.get_pending_count(), 2)

        with store._lock:
            pending_items = dict(store._pending)

        req_a = [k for k, v in pending_items.items() if v.session_id == "session_A"][0]
        req_b = [k for k, v in pending_items.items() if v.session_id == "session_B"][0]

        # 1. Expire session A only
        expired_count = store.expire_session("session_A")
        self.assertEqual(expired_count, 1)

        # 2. Verify approval A is no longer pending and worker A wakes with False
        t_a.join(timeout=2.0)
        self.assertFalse(t_a.is_alive())
        self.assertFalse(res_a[0], "Worker A must wake with approved=False")

        # 3. Verify approval B is STILL PENDING
        self.assertEqual(store.get_pending_count(), 1)
        with store._lock:
            self.assertIn(req_b, store._pending)
            self.assertEqual(store._pending[req_b].status, ApprovalState.PENDING)

        # 4. Attempt to resolve A -> Fails/Rejects because already expired
        self.assertFalse(store.resolve_approval(req_a, True, session_id="session_A"))

        # 5. Resolve B -> Succeeds because session B was isolated from cancellation
        self.assertTrue(store.resolve_approval(req_b, True, session_id="session_B"))
        t_b.join(timeout=2.0)
        self.assertFalse(t_b.is_alive())
        self.assertTrue(res_b[0], "Worker B must wake with approved=True")
        self.assertEqual(store.get_pending_count(), 0)

    def test_controller_cancel_execution_session_isolation(self) -> None:
        """
        Demonstrates that HostController.cancel_execution("session_A") delegates
        strictly to store.expire_session("session_A"), leaving session_B's pending
        approvals completely unaffected and resolvable.
        """
        store = PendingApprovalStore()
        from ada.core.controller import HostController
        controller = HostController(
            workspace_path=self.workspace,
            root_path=self.workspace,
            pending_approval_store=store,
        )
        controller.start_session("session_A", mode="CODE")
        controller.start_session("session_B", mode="CODE")

        res_a = []
        res_b = []

        def worker_a():
            r = store.request_approval("tool_A", {"path": "a.txt"}, session_id="session_A", timeout=5.0)
            res_a.append(r)

        def worker_b():
            r = store.request_approval("tool_B", {"path": "b.txt"}, session_id="session_B", timeout=5.0)
            res_b.append(r)

        t_a = threading.Thread(target=worker_a)
        t_b = threading.Thread(target=worker_b)
        t_a.start()
        t_b.start()

        for _ in range(50):
            if store.get_pending_count() == 2:
                break
            time.sleep(0.02)

        self.assertEqual(store.get_pending_count(), 2)
        with store._lock:
            pending_items = dict(store._pending)
        req_a = [k for k, v in pending_items.items() if v.session_id == "session_A"][0]
        req_b = [k for k, v in pending_items.items() if v.session_id == "session_B"][0]

        # Call HostController.cancel_execution for session_A
        cancelled = controller.cancel_execution("session_A")
        self.assertTrue(cancelled)

        # Worker A wakes with False, session_A approval expired
        t_a.join(timeout=2.0)
        self.assertFalse(res_a[0])

        # Session B approval is STILL PENDING in store
        self.assertEqual(store.get_pending_count(), 1)
        with store._lock:
            self.assertIn(req_b, store._pending)
            self.assertEqual(store._pending[req_b].status, ApprovalState.PENDING)

        # Resolve Session B via controller
        resolved_b = controller.resolve_approval(req_b, approved=True, session_id="session_B")
        self.assertTrue(resolved_b)
        t_b.join(timeout=2.0)
        self.assertTrue(res_b[0])

    # --- F7: TIMEOUT SEAM TESTS ---

    def test_approval_timeout_seam(self) -> None:
        # Default timeout set to 0.15s via testing seam
        store = PendingApprovalStore(default_timeout=0.15)

        start = time.time()
        # Request approval without resolving it
        approved = store.request_approval("shell", {"executable": "pytest"}, session_id="s1")
        elapsed = time.time() - start

        # Must fail-closed and return False within roughly 0.15 - 0.5s (not 120s!)
        self.assertFalse(approved)
        self.assertLess(elapsed, 2.0)
        self.assertEqual(store.get_pending_count(), 0)

    def test_stdout_is_pure_json_rpc(self) -> None:
        lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"workspace_root": str(self.workspace)}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "start_session", "params": {"session_id": "s1", "mode": "CODE"}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "shutdown"}),
        ]
        in_stream = StringIO("\n".join(lines) + "\n")
        out_stream = StringIO()
        err_stream = StringIO()

        import sys
        old_stderr = sys.stderr
        sys.stderr = err_stream
        try:
            serve_forever(in_stream=in_stream, out_stream=out_stream)
        finally:
            sys.stderr = old_stderr

        out_content = out_stream.getvalue()
        out_lines = [l for l in out_content.splitlines() if l.strip()]

        for line in out_lines:
            obj = json.loads(line)
            self.assertEqual(obj.get("jsonrpc"), "2.0")
            self.assertTrue("id" in obj or "method" in obj)


if __name__ == "__main__":
    unittest.main()
