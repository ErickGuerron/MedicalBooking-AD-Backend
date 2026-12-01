"""Reads served from the replicas while the primary database is down.

Two parts:

* A registry of fallback handlers, keyed by Flask endpoint name (``blueprint.function``). When a
  GET to a registered endpoint fails because Azure SQL is unreachable, the error handler answers
  with the handler's response (the same JSON shape, read from the replica) instead of 503.
* A breaker. After the first failure it stays open for a short window: requests in that window do
  not wait for the driver's connection timeout again. GETs with a fallback go straight to the
  replica; every other request answers 503 READ_ONLY_MODE at once. When the window ends, the next
  request tries Azure SQL again: if it answers, the application is back to normal by itself.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from flask import Response

FallbackHandler = Callable[[], Response]

# Says where a fallback answer was read from: "replica" (Supabase) or "mongo" (MongoDB Atlas).
DATA_SOURCE_HEADER = "X-Data-Source"

_FALLBACKS: dict[str, FallbackHandler] = {}


def register(endpoint: str, handler: FallbackHandler) -> None:
    """Serve ``handler`` for GETs to ``endpoint`` while the primary database is down."""
    _FALLBACKS[endpoint] = handler


def handler_for(endpoint: str | None) -> FallbackHandler | None:
    return _FALLBACKS.get(endpoint) if endpoint else None


class PrimaryBreaker:
    """Open for ``window_seconds`` after a primary failure; closed again when the window ends.

    One per process (each Gunicorn worker keeps its own): no shared state is needed because each
    worker learns about an outage from its own first failed request. A window of 0 disables it.
    """

    def __init__(self, window_seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self._window = window_seconds
        self._clock = clock
        self._open_until = 0.0
        self._lock = threading.Lock()

    def trip(self) -> None:
        if self._window <= 0:
            return
        with self._lock:
            self._open_until = self._clock() + self._window

    def is_open(self) -> bool:
        return self._clock() < self._open_until
