"""A cancellation token: set once from any thread; whoever runs something long checks it or registers a callback."""

import threading
from collections.abc import Callable


class CancellationToken:
    """``cancel()`` is idempotent and thread-safe.

    Callbacks run once, at cancellation (at registration if already cancelled).
    """

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._callbacks: list[Callable[[], None]] = []

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        with self._lock:
            if self._event.is_set():
                return
            self._event.set()
            callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            callback()

    def on_cancel(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register ``callback``; returns a function that unregisters it (a no-op once it ran)."""
        with self._lock:
            if not self._event.is_set():
                self._callbacks.append(callback)
                return lambda: self._remove(callback)
        callback()
        return lambda: None

    def sleep(self, seconds: float) -> bool:
        """Sleep ``seconds`` (a retry back-off, a poll), cut short by a cancellation; True when cancelled."""
        return self._event.wait(seconds)

    def _remove(self, callback: Callable[[], None]) -> None:
        with self._lock:
            if callback in self._callbacks:
                self._callbacks.remove(callback)
