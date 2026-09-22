"""
Thread-safe Cancellation Signal primitive for ADA 0.5.
Provides atomic state management and callback registration for active operation cancellation.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, List


class CancellationSignal:
    """Thread-safe active cancellation signal."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._is_cancelled = False
        self._callbacks: List[Callable[[], None]] = []

    def is_cancelled(self) -> bool:
        with self._lock:
            return self._is_cancelled

    def is_requested(self) -> bool:
        """Alias for is_cancelled for compatibility with runtime/job checks."""
        with self._lock:
            return self._is_cancelled

    def cancel(self) -> None:
        with self._lock:
            if self._is_cancelled:
                return
            self._is_cancelled = True
            cbs = list(self._callbacks)
        for cb in cbs:
            try:
                cb()
            except Exception:
                pass

    def register_callback(self, callback: Callable[[], None]) -> None:
        with self._lock:
            if self._is_cancelled:
                cb_to_run = callback
            else:
                self._callbacks.append(callback)
                cb_to_run = None
        if cb_to_run:
            try:
                cb_to_run()
            except Exception:
                pass

    def unregister_callback(self, callback: Callable[[], None]) -> None:
        with self._lock:
            if callback in self._callbacks:
                self._callbacks.remove(callback)


__all__ = ["CancellationSignal"]
