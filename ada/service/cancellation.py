"""
CancellationSignal Abstraction (Phase 12.6)
Provides thread-safe, transport-agnostic cancellation signal propagation.
"""

import threading
from typing import Callable, List, Optional

class CancellationSignal:
    """
    Thread-safe signal indicating cancellation intent.
    Encapsulates cancellation state without requiring OS process handles or subprocess logic.
    """

    def __init__(self) -> None:
        self._requested_event = threading.Event()
        self._callbacks: List[Callable[[], None]] = []
        self._lock = threading.Lock()

    def is_requested(self) -> bool:
        """Returns True if cancellation has been requested."""
        return self._requested_event.is_set()

    def request(self) -> bool:
        """
        Triggers the cancellation signal.
        Returns True if this call initiated the cancellation, False if already requested.
        Fires all registered callbacks in a thread-safe manner.
        """
        with self._lock:
            if self._requested_event.is_set():
                return False
            self._requested_event.set()
            callbacks_to_call = list(self._callbacks)

        for callback in callbacks_to_call:
            try:
                callback()
            except Exception:
                pass
        return True

    def register_callback(self, callback: Callable[[], None]) -> None:
        """
        Registers a callback to be invoked when cancellation is requested.
        If cancellation has already been requested, callback is invoked immediately.
        """
        with self._lock:
            if not self._requested_event.is_set():
                if callback not in self._callbacks:
                    self._callbacks.append(callback)
                return

        # If already set, invoke outside lock
        try:
            callback()
        except Exception:
            pass

    def unregister_callback(self, callback: Callable[[], None]) -> None:
        """Unregisters a previously registered callback."""
        with self._lock:
            if callback in self._callbacks:
                self._callbacks.remove(callback)

    def wait(self, timeout: Optional[float] = None) -> bool:
        """Waits until cancellation is requested or timeout expires."""
        return self._requested_event.wait(timeout=timeout)
