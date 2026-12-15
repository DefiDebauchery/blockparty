"""Client middleware: response caching and retry/backoff configuration.

These are standalone utilities used by both the async and sync clients
to handle cross-cutting concerns without duplicating logic.
"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Hashable, Mapping
from dataclasses import dataclass
from typing import Any

from blockparty.client._transport import TransportConnectionError, TransportHTTPError, TransportTimeout
from blockparty.exceptions import RateLimitError

# ---------------------------------------------------------------------------
# Response cache
# ---------------------------------------------------------------------------


class ResponseCache:
    """Bounded TTL cache keyed by request parameters.

    Because every entry shares the same TTL, insertion order *is* expiry
    order.  Each :meth:`set` therefore sweeps expired entries off the front
    of the dict in O(expired), and evicts the oldest entry once *maxsize*
    is reached, so memory stays bounded in long-running processes (e.g.
    paginating through thousands of distinct requests).

    Reads are lock-free and never mutate; writes take a lock so concurrent
    sync threads sharing one client cannot race the eviction sweep.
    """

    __slots__ = ("_store", "_ttl", "_maxsize", "_lock")

    def __init__(self, ttl: int = 30, maxsize: int = 256) -> None:
        self._store: dict[Hashable, tuple[float, Any]] = {}
        self._ttl = ttl
        self._maxsize = maxsize
        self._lock = threading.Lock()

    @property
    def ttl(self) -> int:
        return self._ttl

    @staticmethod
    def make_key(params: Mapping[str, str]) -> Hashable:
        """Create a deterministic, order-independent cache key from request parameters."""
        return frozenset(params.items())

    def get(self, key: Hashable) -> Any | None:
        """Return cached value if present and not expired, else None."""
        entry = self._store.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        # Expired entries are left for the next set() sweep, so only writers mutate.
        return value if time.monotonic() < expires_at else None

    def set(self, key: Hashable, value: Any) -> None:
        """Store a value with the configured TTL."""
        if self._ttl <= 0:
            return
        now = time.monotonic()
        with self._lock:
            store = self._store
            store.pop(key, None)  # re-insert at the back to keep expiry order
            while store:
                oldest = next(iter(store))
                if store[oldest][0] > now and len(store) < self._maxsize:
                    break
                del store[oldest]
            store[key] = (now + self._ttl, value)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()

    def __len__(self) -> int:
        return len(self._store)


# ---------------------------------------------------------------------------
# Retry / backoff configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RetryConfig:
    """Exponential backoff with jitter for rounds of transient failures.

    Retries happen in *rounds*: a client first tries every provider once
    (falling back immediately, as without retries).  Only if **every**
    provider in the round failed with a transient error does it sleep for
    :meth:`delay` and run another round, up to *max_retries* extra rounds.
    A single-provider client therefore gets classic retry-with-backoff, while
    a multi-provider client still fails over without waiting.

    With the defaults, the backoff sleeps add at most about 3 seconds
    (1 s + 2 s, ±25% jitter).  Each extra round also re-sends the requests, so
    when providers are *timing out* a round can take up to one request timeout
    per provider.  Retries still pass through the rate limiter.

    Args:
        max_retries: Extra rounds after the first (``0`` disables retrying).
        backoff_base: Delay before the first retry, in seconds.
        backoff_multiplier: Growth factor applied per retry.
        max_backoff: Upper bound for any single delay, in seconds.
        jitter_factor: Random spread as a fraction of the delay (``0``–``1``).
        retryable_statuses: HTTP status codes considered transient.
    """

    max_retries: int = 2
    backoff_base: float = 1.0
    backoff_multiplier: float = 2.0
    max_backoff: float = 30.0
    jitter_factor: float = 0.25
    retryable_statuses: frozenset[int] = frozenset({429, 500, 502, 503, 504})

    def __post_init__(self) -> None:
        if self.max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if self.backoff_base < 0 or self.max_backoff < 0:
            raise ValueError("backoff delays must be >= 0")
        if not 0.0 <= self.jitter_factor <= 1.0:
            raise ValueError("jitter_factor must be between 0 and 1")

    def delay(self, attempt: int) -> float:
        """Calculate the delay before retry *attempt* (0-indexed)."""
        base = min(self.backoff_base * (self.backoff_multiplier**attempt), self.max_backoff)
        jitter = base * self.jitter_factor
        return max(0.0, base + random.uniform(-jitter, jitter))

    def should_retry_status(self, status_code: int) -> bool:
        return status_code in self.retryable_statuses

    def should_retry(self, error: Exception) -> bool:
        """Whether *error* is transient, i.e. the same request may succeed later.

        Timeouts, connection failures, retryable HTTP statuses, and API-level
        rate-limit errors are transient.  Bad keys, unsupported chains, other
        API errors, and malformed responses are not: repeating the request
        would fail the same way.
        """
        if isinstance(error, TransportHTTPError):
            return self.should_retry_status(error.status_code)
        return isinstance(error, (TransportTimeout, TransportConnectionError, RateLimitError))
