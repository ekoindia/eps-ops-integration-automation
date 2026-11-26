"""Rate limiting for the login route (M12). Standard library only; identical in both services.

`POST /auth/login` is unauthenticated, runs in the threadpool, and every attempt burns 600k
PBKDF2 iterations -- about 0.3 s of a core -- *including for an unknown email*, because the
timing defence deliberately does the same work either way. So it had two problems and no limit:
unmetered online guessing of an operator's password, and unauthenticated CPU exhaustion on a
shared rack (40 concurrent requests pin 40 threads).

Two bounds, and deliberately not a third:

* **per account** -- after `max_failures` wrong passwords inside `window_seconds`, that email is
  refused before any hashing until the oldest failure ages out. A success clears it.
* **concurrency** -- at most `max_concurrent` password checks at once; the rest are refused
  immediately rather than queued, which is what bounds the CPU.
* **not per client IP.** Behind nginx every request arrives from 127.0.0.1, so a per-IP bucket
  would be one global bucket -- and one an attacker could empty to lock every operator out.

In-process state, so a restart forgets it and two workers would each keep their own. Both
services run one worker; this is a brake, not an accounting system.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager

#: Beyond this many tracked emails the oldest are dropped, so a spray of invented addresses
#: cannot grow the table without bound.
_MAX_TRACKED = 10_000


class LoginBusy(Exception):
    """Every password-check slot is in use."""


class LoginLimiter:
    def __init__(
        self,
        *,
        max_failures: int = 5,
        window_seconds: float = 900.0,
        max_concurrent: int = 4,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = {}
        self._slots = threading.BoundedSemaphore(max_concurrent)

    def retry_after(self, email: str) -> float | None:
        """Seconds until this email may try again, or ``None`` if it may try now."""
        key, now = _key(email), self._clock()
        with self._lock:
            recent = self._prune(key, now)
            if recent is None or len(recent) < self.max_failures:
                return None
            return max(0.0, recent[0] + self.window_seconds - now)

    def failed(self, email: str) -> None:
        key, now = _key(email), self._clock()
        with self._lock:
            if key not in self._failures and len(self._failures) >= _MAX_TRACKED:
                self._failures.pop(next(iter(self._failures)))
            self._failures.setdefault(key, deque()).append(now)

    def succeeded(self, email: str) -> None:
        with self._lock:
            self._failures.pop(_key(email), None)

    @contextmanager
    def slot(self) -> Iterator[None]:
        """Hold one password-check slot, or raise ``LoginBusy`` at once."""
        if not self._slots.acquire(blocking=False):
            raise LoginBusy
        try:
            yield
        finally:
            self._slots.release()

    def _prune(self, key: str, now: float) -> deque[float] | None:
        recent = self._failures.get(key)
        if recent is None:
            return None
        while recent and recent[0] <= now - self.window_seconds:
            recent.popleft()
        if not recent:
            del self._failures[key]
            return None
        return recent


def _key(email: str) -> str:
    return email.strip().lower()
