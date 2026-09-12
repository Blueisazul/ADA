import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


class TestServerRealE2E(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp_dir.name).resolve()

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _spawn_server(self, env_overrides: dict = None) -> subprocess.Popen:
        env = os.environ.copy()
        env["ADA_PROVIDER"] = "test-mock"
        env["ADA_TEST_MOCK_TOOL"] = "apply_patch"
        env["ADA_TEST_MOCK_FILE"] = "sample.txt"
        env["ADA_APPROVAL_TIMEOUT"] = "5.0"
        if env_overrides:
            env.update(env_overrides)

        cmd = [sys.executable, "-u", "-m", "ada.server", "--workspace", str(self.workspace)]
        return subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            cwd=str(Path.cwd()),
            env=env,
        )

    def _read_next_json(self, proc: subprocess.Popen, timeout: float = 10.0) -> dict:
        start = time.time()
        while time.time() - start < timeout:
            line = proc.stdout.readline()
            if not line:
                break
            stripped = line.strip()
            if not stripped:
                continue
            try:
                return json.loads(stripped)
            except Exception:
                continue
        raise TimeoutError(f"Timed out waiting for JSON response from server after {timeout}s")

    def test_real_subprocess_approval_concurrency_e2e(self) -> None:
        """
        F1 Mandatory E2E Test:
        Demonstrates that RPC reader thread remains responsive while send_message
        is waiting in ASK_APPROVAL, processes resolve_approval immediately,
        and returns response id=4 before response id=3.
        """
        proc = self._spawn_server()
        try:
            # 1. Initialize
            proc.stdin.write(json.dumps({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"workspace_root": str(self.workspace)},
            }) + "\n")
            proc.stdin.flush()

            init_res = self._read_next_json(proc)
            self.assertEqual(init_res.get("id"), 1)
            self.assertEqual(init_res.get("result", {}).get("protocol_version"), "2.0")

            # 2. Start Session in CODE mode
            proc.stdin.write(json.dumps({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "start_session",
                "params": {"session_id": "sess_e2e", "mode": "CODE"},
            }) + "\n")
            proc.stdin.flush()

            # Read until start_session response
            start_res = None
            while True:
                msg = self._read_next_json(proc)
                if msg.get("id") == 2:
                    start_res = msg
                    break
            self.assertEqual(start_res.get("result", {}).get("session_id"), "sess_e2e")

            # 3. Send Message that triggers apply_patch -> ASK_APPROVAL
            proc.stdin.write(json.dumps({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "send_message",
                "params": {"session_id": "sess_e2e", "prompt": "Create sample.txt"},
            }) + "\n")
            proc.stdin.flush()

            # 4. Wait for approval_requested notification on stdout
            request_id = None
            start_wait = time.time()
            while time.time() - start_wait < 10.0:
                msg = self._read_next_json(proc)
                if msg.get("method") == "event":
                    payload = msg.get("params", {}).get("payload", {})
                    if payload.get("change_type") == "approval_requested":
                        request_id = payload.get("request_id")
                        self.assertEqual(payload.get("session_id"), "sess_e2e")
                        self.assertEqual(payload.get("tool_name"), "apply_patch")
                        break

            self.assertIsNotNone(request_id, "Expected approval_requested notification")

            # F-NEW-1: Prove approval barrier - target file must NOT exist while approval is PENDING
            target_file = self.workspace / "sample.txt"
            self.assertFalse(target_file.exists(), "Approval Barrier: Target file must NOT exist while approval is pending")

            # 5. Send resolve_approval while send_message worker is waiting
            proc.stdin.write(json.dumps({
                "jsonrpc": "2.0",
                "id": 4,
                "method": "resolve_approval",
                "params": {
                    "request_id": request_id,
                    "approved": True,
                    "session_id": "sess_e2e",
                },
            }) + "\n")
            proc.stdin.flush()

            # 6. Read resolve_approval response (MUST arrive before send_message response id=3)
            resolve_res = None
            send_msg_res = None

            while True:
                msg = self._read_next_json(proc)
                if msg.get("id") == 4:
                    resolve_res = msg
                    # Verify send_msg_res has not arrived yet (out-of-order response)
                    self.assertIsNone(send_msg_res)
                    break

            self.assertIsNotNone(resolve_res)
            self.assertTrue(resolve_res.get("result", {}).get("resolved"))

            # 7. Now worker continues, completes mutation, and returns send_message response id=3
            while True:
                msg = self._read_next_json(proc)
                if msg.get("id") == 3:
                    send_msg_res = msg
                    break

            self.assertIsNotNone(send_msg_res)
            self.assertTrue(send_msg_res.get("result", {}).get("success"))

            # 8. Verify disk mutation actually occurred
            target_file = self.workspace / "sample.txt"
            self.assertTrue(target_file.exists(), "Target file must exist after approved mutation")
            self.assertEqual(target_file.read_text(encoding="utf-8").strip(), "mutated content")

            # 9. Shutdown
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 5, "method": "shutdown"}) + "\n")
            proc.stdin.flush()
            shut_res = self._read_next_json(proc)
            self.assertEqual(shut_res.get("id"), 5)

        finally:
            if proc.poll() is None:
                proc.stdin.close()
                proc.wait(timeout=5.0)

    def test_real_subprocess_approval_reject_e2e(self) -> None:
        """
        Demonstrates that rejecting an approval request halts mutation with PermissionError
        and leaves workspace completely untouched.
        """
        proc = self._spawn_server()
        try:
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"workspace_root": str(self.workspace)}}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "start_session", "params": {"session_id": "s_rej", "mode": "CODE"}}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "send_message", "params": {"session_id": "s_rej", "prompt": "Edit"}}) + "\n")
            proc.stdin.flush()

            request_id = None
            while True:
                msg = self._read_next_json(proc)
                if msg.get("method") == "event":
                    payload = msg.get("params", {}).get("payload", {})
                    if payload.get("change_type") == "approval_requested":
                        request_id = payload.get("request_id")
                        break

            self.assertIsNotNone(request_id)

            # Resolve with approved = False (Reject)
            proc.stdin.write(json.dumps({
                "jsonrpc": "2.0",
                "id": 4,
                "method": "resolve_approval",
                "params": {"request_id": request_id, "approved": False, "session_id": "s_rej"},
            }) + "\n")
            proc.stdin.flush()

            resolve_res = None
            send_res = None
            while True:
                msg = self._read_next_json(proc)
                if msg.get("id") == 4:
                    resolve_res = msg
                elif msg.get("id") == 3:
                    send_res = msg
                    break

            self.assertTrue(resolve_res.get("result", {}).get("resolved"))
            self.assertFalse(send_res.get("result", {}).get("success"))

            # Verify NO mutation occurred on workspace
            target_file = self.workspace / "sample.txt"
            self.assertFalse(target_file.exists(), "Rejected action must NOT perform workspace mutation")

        finally:
            if proc.poll() is None:
                proc.stdin.close()
                proc.wait(timeout=5.0)

    def test_real_subprocess_approval_expire_e2e(self) -> None:
        """
        Demonstrates that if host does not respond within approval timeout,
        approval transitions to EXPIRED, fails closed, and NO mutation occurs.
        Uses 0.3s timeout testing seam via ADA_APPROVAL_TIMEOUT.
        """
        proc = self._spawn_server(env_overrides={"ADA_APPROVAL_TIMEOUT": "0.3"})
        try:
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"workspace_root": str(self.workspace)}}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "start_session", "params": {"session_id": "s_exp", "mode": "CODE"}}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "send_message", "params": {"session_id": "s_exp", "prompt": "Edit"}}) + "\n")
            proc.stdin.flush()

            # Client deliberately does NOT resolve approval.
            # Waits for worker to time out and return response id=3
            send_res = None
            while True:
                msg = self._read_next_json(proc, timeout=10.0)
                if msg.get("id") == 3:
                    send_res = msg
                    break

            self.assertIsNotNone(send_res)
            self.assertFalse(send_res.get("result", {}).get("success"))

            # Verify NO mutation
            target_file = self.workspace / "sample.txt"
            self.assertFalse(target_file.exists(), "Expired approval must NOT perform workspace mutation")

        finally:
            if proc.poll() is None:
                proc.stdin.close()
                proc.wait(timeout=5.0)

    def test_real_subprocess_cancel_execution_e2e(self) -> None:
        """
        Demonstrates that cancel_execution expires pending approvals immediately,
        wakes worker, and prevents mutations.
        """
        proc = self._spawn_server()
        try:
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"workspace_root": str(self.workspace)}}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "start_session", "params": {"session_id": "s_cancel", "mode": "CODE"}}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "send_message", "params": {"session_id": "s_cancel", "prompt": "Edit"}}) + "\n")
            proc.stdin.flush()

            # Wait for approval request
            while True:
                msg = self._read_next_json(proc)
                if msg.get("method") == "event":
                    payload = msg.get("params", {}).get("payload", {})
                    if payload.get("change_type") == "approval_requested":
                        break

            # Send cancel_execution
            proc.stdin.write(json.dumps({
                "jsonrpc": "2.0",
                "id": 4,
                "method": "cancel_execution",
                "params": {"session_id": "s_cancel"},
            }) + "\n")
            proc.stdin.flush()

            cancel_res = None
            send_res = None
            while True:
                msg = self._read_next_json(proc)
                if msg.get("id") == 4:
                    cancel_res = msg
                elif msg.get("id") == 3:
                    send_res = msg
                    break

            self.assertTrue(cancel_res.get("result", {}).get("cancelled"))
            self.assertEqual(send_res.get("result", {}).get("status"), "cancelled")

            # Verify NO mutation
            target_file = self.workspace / "sample.txt"
            self.assertFalse(target_file.exists(), "Cancelled execution must NOT perform workspace mutation")

        finally:
            if proc.poll() is None:
                proc.stdin.close()
                proc.wait(timeout=5.0)

    def test_real_subprocess_disconnect_eof_e2e(self) -> None:
        """
        Demonstrates that if host closes stdin (disconnect/crash) while an approval
        is pending, server expires approvals fail-closed, shuts down cleanly,
        and NO mutation occurs.
        """
        proc = self._spawn_server()
        try:
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"workspace_root": str(self.workspace)}}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "start_session", "params": {"session_id": "s_disc", "mode": "CODE"}}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "send_message", "params": {"session_id": "s_disc", "prompt": "Edit"}}) + "\n")
            proc.stdin.flush()

            # Wait for approval request
            while True:
                msg = self._read_next_json(proc)
                if msg.get("method") == "event":
                    payload = msg.get("params", {}).get("payload", {})
                    if payload.get("change_type") == "approval_requested":
                        break

            # Host disconnects / closes transport stdin
            proc.stdin.close()

            # Server must detect EOF, expire approvals, and terminate cleanly
            proc.wait(timeout=5.0)
            self.assertEqual(proc.returncode, 0)

            # Verify NO mutation
            target_file = self.workspace / "sample.txt"
            self.assertFalse(target_file.exists(), "Host disconnect must NOT perform workspace mutation")

        finally:
            if proc.poll() is None:
                proc.kill()

    def test_real_subprocess_cross_session_resolve_rejected_e2e(self) -> None:
        """
        Demonstrates session isolation (F6):
        Session B cannot resolve an approval request belonging to Session A.
        """
        proc = self._spawn_server()
        try:
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"workspace_root": str(self.workspace)}}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "start_session", "params": {"session_id": "sess_A", "mode": "CODE"}}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "start_session", "params": {"session_id": "sess_B", "mode": "CODE"}}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 4, "method": "send_message", "params": {"session_id": "sess_A", "prompt": "Edit"}}) + "\n")
            proc.stdin.flush()

            request_id = None
            while True:
                msg = self._read_next_json(proc)
                if msg.get("method") == "event":
                    payload = msg.get("params", {}).get("payload", {})
                    if payload.get("change_type") == "approval_requested":
                        request_id = payload.get("request_id")
                        break

            self.assertIsNotNone(request_id)
            target_file = self.workspace / "sample.txt"
            self.assertFalse(target_file.exists(), "Target file must NOT exist while approval is pending")

            # 1. Attempt to resolve using Session B -> Rejected (resolved: false)
            proc.stdin.write(json.dumps({
                "jsonrpc": "2.0",
                "id": 5,
                "method": "resolve_approval",
                "params": {"request_id": request_id, "approved": True, "session_id": "sess_B"},
            }) + "\n")
            proc.stdin.flush()

            cross_res = None
            while True:
                msg = self._read_next_json(proc)
                if msg.get("id") == 5:
                    cross_res = msg
                    break

            self.assertFalse(cross_res.get("result", {}).get("resolved"), "Cross-session approval resolution must return False")

            # 2. Resolve using authorized Session A -> Accepted (resolved: true)
            proc.stdin.write(json.dumps({
                "jsonrpc": "2.0",
                "id": 6,
                "method": "resolve_approval",
                "params": {"request_id": request_id, "approved": True, "session_id": "sess_A"},
            }) + "\n")
            proc.stdin.flush()

            auth_res = None
            send_res = None
            while True:
                msg = self._read_next_json(proc)
                if msg.get("id") == 6:
                    auth_res = msg
                elif msg.get("id") == 4:
                    send_res = msg
                    break

            self.assertTrue(auth_res.get("result", {}).get("resolved"))
            self.assertTrue(send_res.get("result", {}).get("success"))

            target_file = self.workspace / "sample.txt"
            self.assertTrue(target_file.exists())

        finally:
            if proc.poll() is None:
                proc.stdin.close()
                proc.wait(timeout=5.0)


if __name__ == "__main__":
    unittest.main()
