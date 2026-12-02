"""The event bus (B2, B18): every output is a subscriber. Delivery is ordered and thread-safe; a sink that fails is
reported once and dropped, and never stops the run (B19)."""

import threading
import traceback
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from csorchestrator.domain.events import RunEvent

Sink = Callable[[RunEvent], None]


@dataclass(frozen=True, kw_only=True)
class SinkFailure:
    sink: str
    error: BaseException
    traceback: str


class EventBus:
    def __init__(self, *, history: int = 200) -> None:
        self._lock = threading.RLock()
        self._sinks: list[Sink] = []
        self._recent: deque[RunEvent] = deque(maxlen=history)
        self._failures: list[SinkFailure] = []

    def subscribe(self, sink: Sink) -> Callable[[], None]:
        """Add ``sink``; returns a function that removes it."""
        with self._lock:
            self._sinks.append(sink)
        return lambda: self._unsubscribe(sink)

    def publish(self, event: RunEvent) -> None:
        with self._lock:
            self._recent.append(event)
            for sink in list(self._sinks):
                try:
                    sink(event)
                except Exception as e:  # a sink never stops the run
                    self._unsubscribe(sink)
                    name = getattr(sink, "__qualname__", type(sink).__qualname__)
                    self._failures.append(SinkFailure(sink=name, error=e, traceback=traceback.format_exc()))

    @property
    def recent(self) -> tuple[RunEvent, ...]:
        """The last events, oldest first: for bug reports."""
        with self._lock:
            return tuple(self._recent)

    def take_failures(self) -> list[SinkFailure]:
        """The sinks that failed (and were dropped) since the last call."""
        with self._lock:
            failures, self._failures = self._failures, []
            return failures

    def _unsubscribe(self, sink: Sink) -> None:
        with self._lock:
            if sink in self._sinks:
                self._sinks.remove(sink)
