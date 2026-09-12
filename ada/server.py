"""
ADA 0.4 JSON-RPC 2.0 Stdio Server Adapter.
Provides a robust, line-delimited JSON-RPC 2.0 IPC interface over stdio.
Isolates stdout exclusively for JSON-RPC payloads and directs all logs/diagnostics to stderr.
Separates I/O transport reader from request execution workers to prevent approval deadlocks.
"""

import argparse
from dataclasses import asdict, is_dataclass
import json
import os
from pathlib import Path
import sys
import threading
import traceback
from typing import Any, Dict, Optional, Tuple

from ada.core.controller import HostController
from ada.events.models import Event
from ada.tools.approvals import PendingApprovalStore

MAX_PAYLOAD_BYTES = 10 * 1024 * 1024  # 10 MB


class BoundedLineReader:
    """
    Reads line-delimited input with strict maximum line size enforcement.
    Reads chunked to ensure memory never exceeds max_bytes + buffer_chunk_size.
    Discards oversized lines safely until newline without corrupting subsequent lines.
    """

    def __init__(
        self,
        stream: Any,
        max_bytes: int = MAX_PAYLOAD_BYTES,
        chunk_size: int = 65536,
    ) -> None:
        if hasattr(stream, "buffer") and stream.buffer is not None:
            self.stream = stream.buffer
        else:
            self.stream = stream
        self.max_bytes = max_bytes
        self.chunk_size = chunk_size
        self._buffer = bytearray()

    def _read_chunk(self) -> bytes:
        if hasattr(self.stream, "read1"):
            chunk = self.stream.read1(self.chunk_size)
        else:
            chunk = self.stream.read(self.chunk_size)
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        return chunk or b""

    def read_line(self) -> Tuple[Optional[str], bool]:
        """
        Reads one line delimited by newline (\\n).
        Returns:
            (line_str, False) on valid line.
            (None, True) if line exceeded max_bytes (remainder safely discarded).
            (None, False) on EOF.
        """
        while True:
            # Check if newline is already in buffer
            nl_pos = self._buffer.find(b"\n")
            if nl_pos != -1:
                if nl_pos > self.max_bytes:
                    del self._buffer[: nl_pos + 1]
                    return (None, True)
                else:
                    line_bytes = bytes(self._buffer[:nl_pos])
                    del self._buffer[: nl_pos + 1]
                    if line_bytes.endswith(b"\r"):
                        line_bytes = line_bytes[:-1]
                    return (line_bytes.decode("utf-8", errors="replace"), False)

            # No newline in buffer. Check if current buffer already exceeds max_bytes:
            if len(self._buffer) > self.max_bytes:
                self._buffer.clear()
                while True:
                    chunk = self._read_chunk()
                    if not chunk:
                        return (None, True)
                    discard_nl = chunk.find(b"\n")
                    if discard_nl != -1:
                        self._buffer.extend(chunk[discard_nl + 1 :])
                        return (None, True)

            # Need more data from stream
            chunk = self._read_chunk()
            if not chunk:
                # EOF reached
                if not self._buffer:
                    return (None, False)
                if len(self._buffer) > self.max_bytes:
                    self._buffer.clear()
                    return (None, True)
                line_bytes = bytes(self._buffer)
                self._buffer.clear()
                if line_bytes.endswith(b"\r"):
                    line_bytes = line_bytes[:-1]
                return (line_bytes.decode("utf-8", errors="replace"), False)

            self._buffer.extend(chunk)


class ADAServer:
    """
    JSON-RPC 2.0 stdio server adapter for HostController.
    Manages serialized stdout communication and dispatches blocking requests to workers.
    """

    def __init__(
        self,
        workspace_root: Optional[Path] = None,
        out_stream: Optional[Any] = None,
        approval_timeout: float = 120.0,
    ) -> None:
        self.workspace_root: Optional[Path] = None
        self.controller: Optional[HostController] = None
        self.pending_approval_store: Optional[PendingApprovalStore] = None
        self.subscription_handle: Optional[Any] = None
        self.is_initialized: bool = False
        self.is_shutdown: bool = False
        self.stdout_lock = threading.Lock()
        self.out_stream = out_stream or sys.stdout
        env_timeout = os.getenv("ADA_APPROVAL_TIMEOUT")
        self.approval_timeout = float(env_timeout) if env_timeout else approval_timeout
        self._workers: list[threading.Thread] = []
        self._workers_lock = threading.Lock()

        if workspace_root:
            self._do_initialize(workspace_root)

    def _send_json(self, payload: Dict[str, Any]) -> None:
        """Single serialized output writer. Writes complete JSON line and flushes under lock."""
        with self.stdout_lock:
            line = json.dumps(payload, ensure_ascii=False)
            self.out_stream.write(line + "\n")
            self.out_stream.flush()

    def _do_initialize(self, workspace_path: Path) -> Dict[str, Any]:
        resolved_ws = workspace_path.resolve()
        if not resolved_ws.exists() or not resolved_ws.is_dir():
            raise ValueError(f"Workspace path does not exist or is not a directory: {resolved_ws}")

        self.pending_approval_store = PendingApprovalStore(default_timeout=self.approval_timeout)
        self.controller = HostController(
            workspace_path=resolved_ws,
            root_path=resolved_ws,
            pending_approval_store=self.pending_approval_store,
            approval_timeout=self.approval_timeout,
        )
        self.subscription_handle = self.controller.subscribe(self._on_core_event)
        self.workspace_root = resolved_ws
        self.is_initialized = True

        return {
            "protocol_version": "2.0",
            "server_version": "0.4.8.2",
            "capabilities": {
                "modes": ["ASK", "ARCHITECT", "CODE"],
                "approvals": True,
                "streaming_events": True,
            },
            "workspace": str(resolved_ws),
        }

    def _on_core_event(self, event: Event) -> None:
        """
        Callback triggered whenever ADA EventStream publishes an event.
        Serializes event to JSON-RPC notification and writes to out_stream cleanly under stdout_lock.
        """
        if self.is_shutdown:
            return

        try:
            ev_type = event.type.value if hasattr(event.type, "value") else str(event.type)
            safe_payload = self._make_json_safe(event.payload)

            notification = {
                "jsonrpc": "2.0",
                "method": "event",
                "params": {
                    "session_id": event.session_id,
                    "event_type": ev_type,
                    "payload": safe_payload,
                    "timestamp": str(event.timestamp),
                },
            }
            self._send_json(notification)
        except Exception as error:
            sys.stderr.write(f"[ADA Server] Error serializing EventStream event: {error}\n")
            sys.stderr.flush()

    def _make_json_safe(self, obj: Any) -> Any:
        if obj is None or isinstance(obj, (int, float, str, bool)):
            return obj
        if isinstance(obj, Path):
            return str(obj)
        if isinstance(obj, dict):
            return {str(k): self._make_json_safe(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple, set)):
            return [self._make_json_safe(item) for item in obj]
        if is_dataclass(obj) and not isinstance(obj, type):
            return self._make_json_safe(asdict(obj))
        if hasattr(obj, "to_dict") and callable(obj.to_dict):
            return self._make_json_safe(obj.to_dict())
        return str(obj)

    def handle_request(self, req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}

        if not isinstance(params, dict):
            return self._make_error(req_id, -32602, "Invalid params: params must be an object")

        try:
            if method == "initialize":
                ws_str = params.get("workspace_root")
                if not ws_str or not isinstance(ws_str, str):
                    return self._make_error(req_id, -32602, "Invalid params: 'workspace_root' required")

                req_ws = Path(ws_str).resolve()
                if self.is_initialized:
                    if req_ws != self.workspace_root:
                        return self._make_error(req_id, -32602, f"Workspace already initialized to '{self.workspace_root}'")
                    return self._make_result(req_id, {
                        "protocol_version": "2.0",
                        "server_version": "0.4.8.2",
                        "capabilities": {"modes": ["ASK", "ARCHITECT", "CODE"], "approvals": True, "streaming_events": True},
                        "workspace": str(self.workspace_root),
                    })

                init_data = self._do_initialize(req_ws)
                return self._make_result(req_id, init_data)

            if not self.is_initialized and method != "shutdown":
                return self._make_error(req_id, -32600, "Server not initialized. Call 'initialize' first.")

            if method == "start_session":
                sid = params.get("session_id")
                mode = params.get("mode", "CODE")
                state = self.controller.start_session(session_id=sid, mode=mode)
                return self._make_result(req_id, {
                    "session_id": state.session_id,
                    "active_mode": state.active_mode,
                    "workspace_path": state.workspace_path,
                })

            if method == "send_message":
                sid = params.get("session_id")
                prompt = params.get("prompt")
                if not sid or not prompt or not isinstance(sid, str) or not isinstance(prompt, str):
                    return self._make_error(req_id, -32602, "Invalid params: 'session_id' and 'prompt' required strings")

                # Dispatch potentially blocking send_message execution to dedicated worker
                worker = threading.Thread(
                    target=self._run_send_message_worker,
                    args=(req_id, sid, prompt),
                    name=f"ada-send-msg-{req_id}",
                    daemon=True,
                )
                with self._workers_lock:
                    self._workers.append(worker)
                worker.start()
                return None

            if method == "set_session_mode":
                sid = params.get("session_id")
                mode = params.get("mode")
                if not sid or not mode or not isinstance(sid, str) or not isinstance(mode, str):
                    return self._make_error(req_id, -32602, "Invalid params: 'session_id' and 'mode' required strings")

                state = self.controller.set_session_mode(session_id=sid, mode=mode)
                return self._make_result(req_id, {
                    "session_id": state.session_id,
                    "active_mode": state.active_mode,
                })

            if method == "cancel_execution":
                sid = params.get("session_id")
                if not sid or not isinstance(sid, str):
                    return self._make_error(req_id, -32602, "Invalid params: 'session_id' required string")

                cancelled = self.controller.cancel_execution(session_id=sid)
                return self._make_result(req_id, {"session_id": sid, "cancelled": cancelled})

            if method == "resolve_approval":
                request_id = params.get("request_id")
                approved = params.get("approved")
                session_id = params.get("session_id")
                if not request_id or approved is None or not isinstance(request_id, str) or not isinstance(approved, bool):
                    return self._make_error(req_id, -32602, "Invalid params: 'request_id' (str) and 'approved' (bool) required")

                resolved = self.controller.resolve_approval(
                    request_id=request_id,
                    approved=approved,
                    session_id=session_id,
                )
                return self._make_result(req_id, {"request_id": request_id, "resolved": resolved})

            if method == "close_session":
                sid = params.get("session_id")
                if not sid or not isinstance(sid, str):
                    return self._make_error(req_id, -32602, "Invalid params: 'session_id' required string")

                self.controller.close_session(session_id=sid)
                return self._make_result(req_id, {"session_id": sid, "closed": True})

            if method == "shutdown":
                self.shutdown()
                return self._make_result(req_id, {"status": "shutdown"})

            return self._make_error(req_id, -32601, f"Method not found: {method}")

        except ValueError as error:
            return self._make_error(req_id, -32602, str(error))
        except Exception as error:
            sys.stderr.write(f"[ADA Server Error] Exception handling method '{method}':\n{traceback.format_exc()}\n")
            sys.stderr.flush()
            return self._make_error(req_id, -32603, f"Internal server error: {error}")

    def _run_send_message_worker(self, req_id: Any, sid: str, prompt: str) -> None:
        """Worker thread body executing send_message and sending serialized JSON response."""
        try:
            result = self.controller.send_message(session_id=sid, prompt=prompt)
            if not self.is_shutdown:
                res = self._make_result(req_id, {
                    "session_id": result.session_id,
                    "success": result.success,
                    "status": result.status,
                    "output": result.output,
                    "summary": result.summary,
                    "mode_used": result.mode_used,
                    "iterations": result.iterations,
                    "errors": result.errors,
                    "metadata": self._make_json_safe(result.metadata),
                })
                self._send_json(res)
        except ValueError as error:
            if not self.is_shutdown:
                err = self._make_error(req_id, -32602, str(error))
                self._send_json(err)
        except Exception as error:
            sys.stderr.write(f"[ADA Server Worker Error] Exception handling send_message:\n{traceback.format_exc()}\n")
            sys.stderr.flush()
            if not self.is_shutdown:
                err = self._make_error(req_id, -32603, f"Internal server error: {error}")
                self._send_json(err)
        finally:
            with self._workers_lock:
                self._workers = [w for w in self._workers if w.is_alive() and w != threading.current_thread()]

    def shutdown(self) -> None:
        if self.is_shutdown:
            return
        self.is_shutdown = True
        if self.pending_approval_store:
            self.pending_approval_store.expire_all()
        if self.controller and self.subscription_handle:
            try:
                self.controller.unsubscribe(self.subscription_handle)
            except Exception:
                pass
        if self.controller:
            for sid in self.controller.list_sessions():
                try:
                    self.controller.close_session(sid)
                except Exception:
                    pass

        with self._workers_lock:
            active = list(self._workers)
        for w in active:
            if w.is_alive() and w != threading.current_thread():
                w.join(timeout=0.5)

    def _make_result(self, req_id: Any, result: Any) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def _make_error(self, req_id: Any, code: int, message: str) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _monitor_parent_process(server: ADAServer, parent_pid: int) -> None:
    """Secondary PPID supervisor thread to clean up orphaned Python server process if parent dies."""
    while not server.is_shutdown:
        try:
            current_ppid = os.getppid()
            if current_ppid != parent_pid or current_ppid in (0, 1):
                sys.stderr.write("[ADA Server Supervisor] Parent process died. Shutting down server...\n")
                sys.stderr.flush()
                server.shutdown()
                sys.exit(0)
        except Exception:
            pass
        threading.Event().wait(2.0)


def serve_forever(
    server: Optional[ADAServer] = None,
    in_stream: Optional[Any] = None,
    out_stream: Optional[Any] = None,
) -> None:
    in_f = in_stream or sys.stdin
    out_f = out_stream or sys.stdout

    if server is None:
        server = ADAServer(out_stream=out_f)
    elif out_stream is not None:
        server.out_stream = out_f

    reader = BoundedLineReader(in_f, max_bytes=MAX_PAYLOAD_BYTES)

    try:
        parent_pid = os.getppid()
        if parent_pid > 0:
            sup_thread = threading.Thread(
                target=_monitor_parent_process,
                args=(server, parent_pid),
                daemon=True,
            )
            sup_thread.start()
    except Exception:
        pass

    while not server.is_shutdown:
        try:
            line_str, is_oversized = reader.read_line()
            if is_oversized:
                sys.stderr.write("[ADA Server] Message payload exceeded 10 MB limit.\n")
                sys.stderr.flush()
                err_res = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {
                        "code": -32600,
                        "message": "Invalid Request: Payload size exceeds 10 MB limit",
                    },
                }
                server._send_json(err_res)
                continue

            if line_str is None:
                # EOF reached!
                sys.stderr.write("[ADA Server] Transport stdin closed (EOF). Initiating fail-closed shutdown...\n")
                sys.stderr.flush()
                server.shutdown()
                break

            stripped = line_str.strip()
            if not stripped:
                continue

            try:
                req = json.loads(stripped)
            except Exception:
                sys.stderr.write("[ADA Server] JSON parse error.\n")
                sys.stderr.flush()
                err_res = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error: Invalid JSON"},
                }
                server._send_json(err_res)
                continue

            if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or "method" not in req:
                req_id = req.get("id") if isinstance(req, dict) else None
                err_res = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32600,
                        "message": "Invalid Request: Must be a JSON-RPC 2.0 object with 'method'",
                    },
                }
                server._send_json(err_res)
                continue

            res = server.handle_request(req)
            if res is not None:
                server._send_json(res)

        except Exception as error:
            sys.stderr.write(f"[ADA Server Fatal Exception in serve loop]: {error}\n{traceback.format_exc()}\n")
            sys.stderr.flush()
            server.shutdown()
            break


def main() -> None:
    parser = argparse.ArgumentParser(description="ADA 0.4 JSON-RPC 2.0 Stdio Server")
    parser.add_argument("--workspace", type=str, help="Initial workspace directory path")
    args = parser.parse_args()

    ws_path = Path(args.workspace).resolve() if args.workspace else None
    server = ADAServer(workspace_root=ws_path)
    serve_forever(server=server)


if __name__ == "__main__":
    main()
