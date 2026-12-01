"""Limits on sign-in, sign-up and account-lookup attempts.

A sliding window held in memory, which suits a single server process:

* an attempt is counted **before** it is processed, and checking and counting
  happen under one lock, so a burst of parallel guesses cannot slip through
  between the two;
* the tight limit is per account *and* address, so one person guessing does not
  lock the real owner out from somewhere else; looser limits per account and per
  address catch guessing spread across either;
* the counts reset when the server restarts, and are not shared between
  processes. A deployment with several workers needs a shared store.

The address is the one the connection came from. ``X-Forwarded-For`` is ignored
because anyone can send it; behind a proxy, every user would share the proxy's
address until the proxy is configured as trusted by the web server itself.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, Dict, Sequence

__all__ = ["Rule", "SlidingWindow", "account_key", "LOGIN_PER_PAIR", "LOGIN_PER_ACCOUNT",
           "LOGIN_PER_ADDRESS", "REGISTER_PER_ADDRESS", "LOOKUP_PER_ADDRESS"]

_MAX_KEYS = 20_000


@dataclass(frozen=True)
class Rule:
    name: str
    limit: int
    window_seconds: int


LOGIN_PER_PAIR = Rule("login-pair", 5, 5 * 60)
LOGIN_PER_ACCOUNT = Rule("login-account", 20, 15 * 60)
LOGIN_PER_ADDRESS = Rule("login-address", 30, 5 * 60)
REGISTER_PER_ADDRESS = Rule("register-address", 20, 10 * 60)
LOOKUP_PER_ADDRESS = Rule("lookup-address", 30, 5 * 60)


def account_key(contact: str) -> str:
    """One key per account, however a phone number is typed.

    Without this, "+91…", "0…" and the bare ten digits would each get their own
    allowance against the same account.
    """
    cleaned = (contact or "").strip().lower()
    digits = "".join(c for c in cleaned if c.isdigit())
    if "@" not in cleaned and len(digits) >= 10:
        return digits[-10:]
    return cleaned


class SlidingWindow:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._hits: Dict[str, Deque[float]] = {}
        self._windows: Dict[str, int] = {}
        self._lock = threading.Lock()

    def _live(self, key: str, window: int, now: float) -> Deque[float]:
        hits = self._hits.get(key)
        if hits is None:
            hits = self._hits[key] = deque()
            self._windows[key] = window
        while hits and hits[0] <= now - window:
            hits.popleft()
        return hits

    def _prune(self, now: float) -> None:
        if len(self._hits) < _MAX_KEYS:
            return
        for key in list(self._hits):
            hits = self._hits[key]
            if not hits or hits[-1] <= now - self._windows[key]:
                del self._hits[key], self._windows[key]
        while len(self._hits) >= _MAX_KEYS:      # still full: forget the oldest
            key = next(iter(self._hits))
            del self._hits[key], self._windows[key]

    def attempt(self, checks: Sequence[tuple]) -> int:
        """Count one attempt against every ``(rule, subject)``.

        Returns 0 if allowed. Otherwise the number of seconds to wait, and
        nothing is counted, so retrying while blocked does not extend the block.
        """
        with self._lock:
            now = self._clock()
            self._prune(now)
            wait = 0.0
            queues = []
            for rule, subject in checks:
                hits = self._live(f"{rule.name}|{subject}", rule.window_seconds, now)
                if len(hits) >= rule.limit:
                    wait = max(wait, hits[0] + rule.window_seconds - now)
                queues.append(hits)
            if wait > 0:
                return max(1, math.ceil(wait))
            for hits in queues:
                hits.append(now)
            return 0

    def clear(self, rule: Rule, subject: str) -> None:
        with self._lock:
            hits = self._hits.get(f"{rule.name}|{subject}")
            if hits is not None:
                hits.clear()

    def forgive(self, rule: Rule, subject: str) -> None:
        """Take back the most recent attempt: it turned out to be legitimate."""
        with self._lock:
            hits = self._hits.get(f"{rule.name}|{subject}")
            if hits:
                hits.pop()
