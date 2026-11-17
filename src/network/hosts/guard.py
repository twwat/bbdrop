"""Pieces shared by the adapters that guard a host's API: the request spacer
and the key digest.

Only the spacing and the digest are shared. Each host keeps its own refusal
and cool-down rules.
"""

from __future__ import annotations

import hashlib
import threading
from contextlib import contextmanager
from typing import Any, Callable, Iterator


def key_digest(key: str) -> str:
    """The name the guards and the cache use for an API key."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


class RequestSpacer:
    """One request at a time, at least ``min_gap`` seconds apart.

    ``clock()`` returns an object with ``monotonic()`` and ``sleep()``. It is
    called on every use, so a host that passes ``lambda: time`` follows a test
    that patches its module's ``time``.
    """

    def __init__(self, min_gap: float, clock: Callable[[], Any]):
        self._min_gap = min_gap
        self._clock = clock
        self._lock = threading.Lock()
        self._last = 0.0

    @contextmanager
    def slot(self) -> Iterator[None]:
        """Hold the spacer's lock for the whole ``with`` block. On entry, sleep
        until ``min_gap`` has passed since the previous slot's entry, then
        record the entry time."""
        with self._lock:
            clock = self._clock()
            wait = self._last + self._min_gap - clock.monotonic()
            if wait > 0:
                clock.sleep(wait)
            self._last = self._clock().monotonic()
            yield

    def reset(self) -> None:
        """Forget the last entry time (for tests)."""
        self._last = 0.0
