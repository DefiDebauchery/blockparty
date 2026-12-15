"""Token bucket rate limiter for a single (provider, credential) pair.

Supports both async and sync acquisition, and dynamic adaptation from
Blockscout's ``X-Ratelimit-*`` response headers.
"""

from __future__ import annotations

import asyncio
import threading
import time


class RateLimitBudget:
    """Token bucket that controls the rate of API requests.

    Each bucket is associated with a single ``(provider, api_key)`` pair.
    Multiple clients sharing the same credential share one bucket.

    The bucket refills at ``rps`` tokens per second, up to a maximum of
    ``rps`` tokens (burst capacity = 1 second worth of requests).

    Acquisition is reservation-based: each caller takes a token immediately
    (the balance may go negative) and then sleeps for exactly as long as its
    reservation needs to be covered.  Waiters are therefore served FIFO with no
    wake-and-retry thundering herd.  The critical section never awaits, so one
    :class:`threading.Lock` safely serves both async and sync callers, and the
    budget is not bound to any particular event loop.

    Args:
        rps: Requests per second (token refill rate and max capacity).
    """

    __slots__ = ("_capacity", "_tokens", "_last_refill", "_lock")

    def __init__(self, rps: float) -> None:
        self._capacity: float = float(rps)
        self._tokens: float = float(rps)  # start full
        self._last_refill: float = time.monotonic()
        self._lock = threading.Lock()

    @property
    def rps(self) -> float:
        """Current requests-per-second rate (reflects adaptive updates)."""
        return self._capacity

    @property
    def capacity(self) -> float:
        """Current maximum token capacity (reflects adaptive updates)."""
        return self._capacity

    # ------------------------------------------------------------------
    # Reservation
    # ------------------------------------------------------------------

    def _reserve(self) -> float:
        """Consume one token and return how long the caller must wait first."""
        with self._lock:
            now = time.monotonic()
            self._tokens = min(self._capacity, self._tokens + (now - self._last_refill) * self._capacity)
            self._last_refill = now
            self._tokens -= 1.0
            return 0.0 if self._tokens >= 0.0 else -self._tokens / self._capacity

    async def acquire(self) -> None:
        """Wait until a token is available, then consume one (async clients)."""
        wait = self._reserve()
        if wait > 0.0:
            await asyncio.sleep(wait)

    def acquire_sync(self) -> None:
        """Block until a token is available, then consume one (sync clients)."""
        wait = self._reserve()
        if wait > 0.0:
            time.sleep(wait)

    # ------------------------------------------------------------------
    # Blockscout header-based adaptive update
    # ------------------------------------------------------------------

    def update_from_headers(self, headers: dict[str, str]) -> None:
        """Adapt the bucket from Blockscout rate limit response headers.

        Not called by the clients yet: transports don't return headers, and
        the headers' meaning needs confirming first.  Blockscout's per-chain
        hosts have been seen sending ``X-Ratelimit-Limit: 10`` with a reset
        about 36 minutes away, which this formula would turn into roughly
        0.005 requests per second.

        Expected headers::

            X-Ratelimit-Limit: 600      (requests per window)
            X-Ratelimit-Remaining: 598
            X-Ratelimit-Reset: 60000    (milliseconds)

        The bucket capacity is recalculated as
        ``limit / (reset_ms / 1000)`` to derive an effective RPS.
        The current token count is set to ``remaining / (reset_ms / 1000)``.
        """
        limit_str = headers.get("x-ratelimit-limit") or headers.get("X-Ratelimit-Limit")
        remaining_str = headers.get("x-ratelimit-remaining") or headers.get("X-Ratelimit-Remaining")
        reset_str = headers.get("x-ratelimit-reset") or headers.get("X-Ratelimit-Reset")

        if not (limit_str and remaining_str and reset_str):
            return

        try:
            limit = int(limit_str)
            remaining = int(remaining_str)
            reset_ms = int(reset_str)
        except (ValueError, TypeError):
            return

        if reset_ms <= 0 or limit <= 0:
            return

        reset_seconds = reset_ms / 1000.0
        new_capacity = limit / reset_seconds
        tokens_remaining = remaining / reset_seconds

        with self._lock:
            self._capacity = new_capacity
            self._tokens = min(new_capacity, tokens_remaining)
            self._last_refill = time.monotonic()

    def __repr__(self) -> str:
        return f"RateLimitBudget(capacity={self._capacity:.1f}, tokens={self._tokens:.1f})"
