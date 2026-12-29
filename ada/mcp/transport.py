"""
Stdlib-only MCP JSON-RPC 2.0 over STDIO transport (Block 5.2 / AD-20).

Security invariants:
- Strictly argv tuple execution (`shell=False`); never interpolates shell strings.
- Bounded outgoing and incoming message sizes (`max_message_bytes`).
- Per-request configurable timeouts with fail-closed subprocess termination.
- Strict JSON-RPC 2.0 frame validation (rejects malformed JSON or unexpected stdout noise).
- Bounded stderr drain thread to prevent pipe deadlocks.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import json
from pathlib import Path
import queue
import re
import subprocess
import threading
import time
from typing import Any, Dict, Mapping, Optional, Tuple

from ada.mcp.errors import (
    MCPMessageTooLargeError,
    MCPProtocolError,
    MCPServerUnavailableError,
    MCPTimeoutError,
)


_SERVER_ID_RE = re.compile(r"^[a-z0-9_]{1,64}$")
DEFAULT_MAX_MESSAGE_BYTES = 1_048_576  # 1 MiB
MIN_MAX_MESSAGE_BYTES = 1_024
DEFAULT_STDERR_MAX_BYTES = 8_192


@dataclass(frozen=True)
class MCPServerConfig:
    """Immutable, validated configuration for a local STDIO MCP server subprocess."""
    server_id: str
    command: Tuple[str, ...]
    cwd: Optional[Path] = None
    env: Optional[Mapping[str, str]] = None
    timeout_seconds: float = 15.0
    max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES
    protocol_version: str = "2024-11-05"

    def __post_init__(self) -> None:
        if not isinstance(self.server_id, str) or not _SERVER_ID_RE.match(self.server_id):
            raise ValueError(
                f"Invalid server_id '{self.server_id}': must match ^[a-z0-9_]{{1,64}}$."
            )
        if isinstance(self.command, str) or not isinstance(self.command, tuple) or not self.command:
            raise ValueError("command must be a non-empty tuple[str, ...] (shell strings are forbidden).")
        for arg in self.command:
            if not isinstance(arg, str) or not arg or "\x00" in arg or "\n" in arg or "\r" in arg:
                raise ValueError("command arguments must be non-empty strings without null/newline characters.")
        if self.timeout_seconds <= 0:
            raise ValueError(f"timeout_seconds must be positive, got {self.timeout_seconds}")
        if self.max_message_bytes < MIN_MAX_MESSAGE_BYTES:
            raise ValueError(
                f"max_message_bytes must be >= {MIN_MAX_MESSAGE_BYTES}, got {self.max_message_bytes}"
            )


class StdioJSONRPCTransport:
    """
    Synchronous JSON-RPC 2.0 client over STDIO using Python stdlib only.
    Manages subprocess lifecycle, bounded reads, timeouts, and clean teardown.
    """

    def __init__(self, config: MCPServerConfig) -> None:
        self.config = config
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._stdout_queue: queue.Queue[Any] = queue.Queue()
        self._stderr_chunks: deque[str] = deque()
        self._stderr_bytes: int = 0
        self._stdout_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._next_id = 1
        self._closed = False

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def get_stderr_tail(self) -> str:
        return "".join(self._stderr_chunks)

    def start(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._closed = False
        self._stdout_queue = queue.Queue()
        self._stderr_chunks.clear()
        self._stderr_bytes = 0

        popen_kwargs: Dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "shell": False,
            "bufsize": 0,
        }
        if self.config.cwd is not None:
            popen_kwargs["cwd"] = str(self.config.cwd)
        if self.config.env is not None:
            popen_kwargs["env"] = dict(self.config.env)

        try:
            self._proc = subprocess.Popen(list(self.config.command), **popen_kwargs)
        except OSError as exc:
            raise MCPServerUnavailableError(
                f"Failed to start MCP server '{self.config.server_id}': {exc}"
            ) from exc

        self._stdout_thread = threading.Thread(
            target=self._read_stdout_loop,
            name=f"ada-mcp-stdout-{self.config.server_id}",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._read_stderr_loop,
            name=f"ada-mcp-stderr-{self.config.server_id}",
            daemon=True,
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _read_stdout_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        limit = self.config.max_message_bytes
        try:
            while True:
                raw = proc.stdout.readline(limit + 1)
                if not raw:
                    self._stdout_queue.put(("EOF", None))
                    break
                if len(raw) > limit:
                    self._force_terminate_proc()
                    self._stdout_queue.put(
                        (
                            "ERROR",
                            MCPMessageTooLargeError(
                                f"MCP server '{self.config.server_id}' message size {len(raw)} > {limit} bytes."
                            ),
                        )
                    )
                    break
                self._stdout_queue.put(("LINE", raw))
        except Exception as exc:
            self._stdout_queue.put(("ERROR", MCPProtocolError(f"Stdout reader failure: {exc}")))

    def _read_stderr_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                chunk = proc.stderr.read(1024)
                if not chunk:
                    break
                text = chunk.decode("utf-8", errors="replace")
                self._stderr_chunks.append(text)
                self._stderr_bytes += len(text)
                while self._stderr_bytes > DEFAULT_STDERR_MAX_BYTES and self._stderr_chunks:
                    dropped = self._stderr_chunks.popleft()
                    self._stderr_bytes -= len(dropped)
        except Exception:
            pass

    def _write_frame(self, payload: Mapping[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None or self._proc.poll() is not None:
            raise MCPServerUnavailableError(
                f"MCP server '{self.config.server_id}' is not running."
            )
        encoded = (json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        if len(encoded) > self.config.max_message_bytes:
            raise MCPMessageTooLargeError(
                f"Outgoing MCP message ({len(encoded)} bytes) exceeds max_message_bytes "
                f"({self.config.max_message_bytes})."
            )
        try:
            self._proc.stdin.write(encoded)
            self._proc.stdin.flush()
        except OSError as exc:
            raise MCPServerUnavailableError(
                f"Failed writing to MCP server '{self.config.server_id}': {exc}"
            ) from exc

    def send_notification(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        with self._lock:
            if not self.is_running:
                self.start()
            frame: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                frame["params"] = params
            self._write_frame(frame)

    def send_request(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        eff_timeout = timeout if timeout is not None else self.config.timeout_seconds
        if eff_timeout <= 0:
            raise ValueError(f"timeout must be positive, got {eff_timeout}")

        with self._lock:
            if not self.is_running:
                self.start()
            req_id = self._next_id
            self._next_id += 1
            frame: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                frame["params"] = params
            self._write_frame(frame)

            deadline = time.monotonic() + eff_timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._force_terminate_proc()
                    raise MCPTimeoutError(
                        f"MCP request '{method}' to '{self.config.server_id}' timed out after {eff_timeout:.2f}s."
                    )
                try:
                    kind, payload = self._stdout_queue.get(timeout=remaining)
                except queue.Empty as exc:
                    self._force_terminate_proc()
                    raise MCPTimeoutError(
                        f"MCP request '{method}' to '{self.config.server_id}' timed out after {eff_timeout:.2f}s."
                    ) from exc

                if kind == "ERROR":
                    raise payload
                if kind == "EOF":
                    stderr_tail = self.get_stderr_tail().strip()
                    suffix = f" stderr={stderr_tail[:200]!r}" if stderr_tail else ""
                    raise MCPServerUnavailableError(
                        f"MCP server '{self.config.server_id}' exited before responding to '{method}'.{suffix}"
                    )

                raw_line: bytes = payload
                stripped = raw_line.strip()
                if not stripped:
                    raise MCPProtocolError(
                        f"MCP server '{self.config.server_id}' emitted unexpected empty stdout line."
                    )
                try:
                    msg = json.loads(stripped.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise MCPProtocolError(
                        f"MCP server '{self.config.server_id}' emitted malformed JSON-RPC output: {exc}"
                    ) from exc

                if not isinstance(msg, dict):
                    raise MCPProtocolError(
                        f"MCP server '{self.config.server_id}' JSON-RPC message must be an object."
                    )
                if msg.get("jsonrpc") != "2.0":
                    raise MCPProtocolError(
                        f"MCP server '{self.config.server_id}' invalid jsonrpc version: {msg.get('jsonrpc')!r}"
                    )

                # Ignore valid server-initiated notifications (no 'id', has 'method')
                if "id" not in msg and "method" in msg:
                    continue

                if msg.get("id") != req_id:
                    raise MCPProtocolError(
                        f"MCP response id mismatch: expected {req_id!r}, got {msg.get('id')!r}."
                    )
                if "result" not in msg and "error" not in msg:
                    raise MCPProtocolError(
                        "MCP JSON-RPC response must contain either 'result' or 'error'."
                    )
                return msg

    def _force_terminate_proc(self) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        proc = self._proc
        if proc is not None:
            try:
                if proc.stdin is not None and not proc.stdin.closed:
                    proc.stdin.close()
            except Exception:
                pass
            self._force_terminate_proc()
            for pipe in (proc.stdout, proc.stderr):
                try:
                    if pipe is not None and not pipe.closed:
                        pipe.close()
                except Exception:
                    pass
        for t in (self._stdout_thread, self._stderr_thread):
            if t is not None and t.is_alive():
                t.join(timeout=1.0)
        self._proc = None

    def __enter__(self) -> "StdioJSONRPCTransport":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
