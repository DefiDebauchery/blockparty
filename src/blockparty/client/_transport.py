"""HTTP transport layer — wraps aiohttp, requests, and httpx.

Provides a uniform interface for making HTTP requests regardless of the
underlying library.  Each transport implementation handles:

- Sending GET requests with query parameters
- Parsing JSON responses
- Mapping library-specific exceptions to blockparty errors
- Session lifecycle (close)

The transport is a dumb pipe: it takes a URL and params dict, returns JSON.
All business logic (param mapping, caching, rate limiting, error classification,
fallback) lives in the client's ``_execute()`` method.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Protocol, runtime_checkable

DEFAULT_TIMEOUT: float = 30.0
"""Total request timeout (seconds) for sessions blockparty creates itself.

User-provided sessions keep whatever timeout configuration they were built with.
"""

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class TransportError(Exception):
    """Base exception for all transport-level errors."""


class TransportTimeout(TransportError):
    """The HTTP request timed out."""


class TransportConnectionError(TransportError):
    """Could not connect to the server."""


class TransportHTTPError(TransportError):
    """The server returned a non-2xx status code.

    Attributes:
        status_code: The HTTP status code.
        body: The start of the response body (up to 200 characters), which
            backends inspect to classify provider-specific errors.
    """

    def __init__(self, status_code: int, message: str = "") -> None:
        self.status_code = status_code
        self.body = message
        super().__init__(f"HTTP {status_code}: {message}" if message else f"HTTP {status_code}")


# ---------------------------------------------------------------------------
# Protocols
# ---------------------------------------------------------------------------


@runtime_checkable
class AsyncTransport(Protocol):
    """Async transport protocol."""

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str],
    ) -> dict[str, Any]: ...

    async def close(self) -> None: ...


@runtime_checkable
class SyncTransport(Protocol):
    """Sync transport protocol."""

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str],
    ) -> dict[str, Any]: ...

    def close(self) -> None: ...


# ---------------------------------------------------------------------------
# Shared response handling
# ---------------------------------------------------------------------------


def _decode(status: int, body: bytes) -> dict[str, Any]:
    """Turn a raw HTTP status + body into a JSON object or a TransportError.

    Every backend funnels through here so that non-2xx statuses, non-JSON
    bodies (e.g. a CDN error page served with ``200``), and non-object
    payloads all surface as :class:`TransportError` — which the client
    treats as fallback-eligible — regardless of the HTTP library.
    """
    if status >= 400:
        raise TransportHTTPError(status, body[:200].decode("utf-8", "replace"))
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise TransportError(f"Invalid JSON response: {exc}") from exc
    if not isinstance(data, dict):
        raise TransportError(f"Expected a JSON object, got {type(data).__name__}")
    return data


@contextmanager
def _aiohttp_errors() -> Iterator[None]:
    import aiohttp

    try:
        yield
    except (aiohttp.ServerTimeoutError, asyncio.TimeoutError) as exc:
        raise TransportTimeout(str(exc) or "Request timed out") from exc
    except aiohttp.ClientConnectionError as exc:  # refused, reset, disconnected, ...
        raise TransportConnectionError(str(exc)) from exc
    except aiohttp.ClientError as exc:
        raise TransportError(str(exc)) from exc


@contextmanager
def _requests_errors() -> Iterator[None]:
    import requests

    try:
        yield
    except requests.exceptions.Timeout as exc:
        raise TransportTimeout(str(exc)) from exc
    except requests.exceptions.ConnectionError as exc:
        raise TransportConnectionError(str(exc)) from exc
    except requests.exceptions.RequestException as exc:
        raise TransportError(str(exc)) from exc


@contextmanager
def _httpx_errors() -> Iterator[None]:
    import httpx

    try:
        yield
    except httpx.TimeoutException as exc:
        raise TransportTimeout(str(exc)) from exc
    except httpx.NetworkError as exc:
        raise TransportConnectionError(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise TransportError(str(exc)) from exc


# ---------------------------------------------------------------------------
# Library adapters
# ---------------------------------------------------------------------------


class AiohttpTransport:
    """Async transport using aiohttp."""

    __slots__ = ("_session",)

    def __init__(self, session: Any) -> None:
        self._session = session

    async def request(self, method: str, url: str, *, params: dict[str, str]) -> dict[str, Any]:
        with _aiohttp_errors():
            async with self._session.request(method, url, params=params) as resp:
                status, body = resp.status, await resp.read()
        return _decode(status, body)

    async def close(self) -> None:
        await self._session.close()


class RequestsTransport:
    """Sync transport using requests.

    ``requests`` has no session-level timeout, so it is passed per request.
    """

    __slots__ = ("_session", "_timeout")

    def __init__(self, session: Any, timeout: float | None = None) -> None:
        self._session = session
        self._timeout = timeout

    def request(self, method: str, url: str, *, params: dict[str, str]) -> dict[str, Any]:
        with _requests_errors():
            resp = self._session.request(method, url, params=params, timeout=self._timeout)
            status, body = resp.status_code, resp.content
        return _decode(status, body)

    def close(self) -> None:
        self._session.close()


class HttpxAsyncTransport:
    """Async transport using httpx."""

    __slots__ = ("_client",)

    def __init__(self, client: Any) -> None:
        self._client = client

    async def request(self, method: str, url: str, *, params: dict[str, str]) -> dict[str, Any]:
        with _httpx_errors():
            resp = await self._client.request(method, url, params=params)
        return _decode(resp.status_code, resp.content)

    async def close(self) -> None:
        await self._client.aclose()


class HttpxSyncTransport:
    """Sync transport using httpx."""

    __slots__ = ("_client",)

    def __init__(self, client: Any) -> None:
        self._client = client

    def request(self, method: str, url: str, *, params: dict[str, str]) -> dict[str, Any]:
        with _httpx_errors():
            resp = self._client.request(method, url, params=params)
        return _decode(resp.status_code, resp.content)

    def close(self) -> None:
        self._client.close()


# ---------------------------------------------------------------------------
# Wrapping user-provided sessions
# ---------------------------------------------------------------------------


def wrap_async_transport(session: Any) -> AsyncTransport:
    """Wrap an existing async session/client in the appropriate transport.

    Known library sessions are matched by concrete type *first*: an
    ``aiohttp.ClientSession`` has ``request`` and ``close`` methods and so
    structurally satisfies :class:`AsyncTransport`, but its ``request``
    returns a response object rather than parsed JSON.  Anything else that
    conforms to :class:`AsyncTransport` (mocks, custom implementations) is
    returned as-is.

    Args:
        session: An ``aiohttp.ClientSession``, ``httpx.AsyncClient``, or any
            object conforming to :class:`AsyncTransport`.

    Raises:
        TypeError: If the session type is not recognized.
    """
    try:
        import aiohttp

        if isinstance(session, aiohttp.ClientSession):
            return AiohttpTransport(session)
    except ImportError:
        pass

    try:
        import httpx

        if isinstance(session, httpx.AsyncClient):
            return HttpxAsyncTransport(session)
    except ImportError:
        pass

    if isinstance(session, AsyncTransport):
        return session

    raise TypeError(
        f"Unsupported async transport: {type(session).__name__}. "
        f"Expected aiohttp.ClientSession, httpx.AsyncClient, or AsyncTransport."
    )


def wrap_sync_transport(session: Any) -> SyncTransport:
    """Wrap an existing sync session/client in the appropriate transport.

    As with :func:`wrap_async_transport`, library sessions are matched by
    concrete type before the structural :class:`SyncTransport` check, since
    ``requests.Session`` and ``httpx.Client`` both look like transports.

    Args:
        session: A ``requests.Session``, ``httpx.Client``, or any object
            conforming to :class:`SyncTransport`.

    Raises:
        TypeError: If the session type is not recognized.
    """
    try:
        import requests

        if isinstance(session, requests.Session):
            return RequestsTransport(session)
    except ImportError:
        pass

    try:
        import httpx

        if isinstance(session, httpx.Client):
            return HttpxSyncTransport(session)
    except ImportError:
        pass

    if isinstance(session, SyncTransport):
        return session

    raise TypeError(
        f"Unsupported sync transport: {type(session).__name__}. "
        f"Expected requests.Session, httpx.Client, or SyncTransport."
    )


# ---------------------------------------------------------------------------
# Transports owned by blockparty
# ---------------------------------------------------------------------------

_ASYNC_BACKENDS = ("aiohttp", "httpx")
_SYNC_BACKENDS = ("requests", "httpx")


def create_async_transport(http_backend: str = "aiohttp") -> tuple[AsyncTransport, bool]:
    """Create a new async transport with :data:`DEFAULT_TIMEOUT` applied.

    Must be called with a running event loop (aiohttp requirement).

    Args:
        http_backend: ``"aiohttp"`` (default) or ``"httpx"``.

    Returns:
        A tuple of ``(transport, owns_session)`` where ``owns_session``
        is always ``True`` (the caller should close it).

    Raises:
        ValueError: If *http_backend* is not a recognized backend name.
    """
    if http_backend == "httpx":
        import httpx

        return HttpxAsyncTransport(httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)), True

    if http_backend == "aiohttp":
        import aiohttp

        return AiohttpTransport(aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=DEFAULT_TIMEOUT))), True

    raise ValueError(f"Unknown async http_backend: {http_backend!r}. Expected 'aiohttp' or 'httpx'.")


def create_sync_transport(http_backend: str = "requests") -> tuple[SyncTransport, bool]:
    """Create a new sync transport with :data:`DEFAULT_TIMEOUT` applied.

    Args:
        http_backend: ``"requests"`` (default) or ``"httpx"``.

    Returns:
        A tuple of ``(transport, owns_session)`` where ``owns_session``
        is always ``True``.

    Raises:
        ValueError: If *http_backend* is not a recognized backend name.
    """
    if http_backend == "httpx":
        import httpx

        return HttpxSyncTransport(httpx.Client(timeout=DEFAULT_TIMEOUT)), True

    if http_backend == "requests":
        import requests

        return RequestsTransport(requests.Session(), timeout=DEFAULT_TIMEOUT), True

    raise ValueError(f"Unknown sync http_backend: {http_backend!r}. Expected 'requests' or 'httpx'.")


class LazyAsyncTransport:
    """An owned async transport whose session is created on first request.

    Deferring creation keeps client/pool constructors usable outside a running
    event loop.  One instance can back many clients (a pool shares one across
    all of its chains, so connections are reused).  After :meth:`close`, the
    next request transparently opens a fresh session.
    """

    __slots__ = ("_http_backend", "_inner")

    def __init__(self, http_backend: str = "aiohttp") -> None:
        if http_backend not in _ASYNC_BACKENDS:
            raise ValueError(f"Unknown async http_backend: {http_backend!r}. Expected 'aiohttp' or 'httpx'.")
        self._http_backend = http_backend
        self._inner: AsyncTransport | None = None

    async def request(self, method: str, url: str, *, params: dict[str, str]) -> dict[str, Any]:
        if self._inner is None:
            self._inner, _ = create_async_transport(self._http_backend)
        return await self._inner.request(method, url, params=params)

    async def close(self) -> None:
        inner, self._inner = self._inner, None
        if inner is not None:
            await inner.close()


class LazySyncTransport:
    """Sync counterpart of :class:`LazyAsyncTransport`."""

    __slots__ = ("_http_backend", "_inner")

    def __init__(self, http_backend: str = "requests") -> None:
        if http_backend not in _SYNC_BACKENDS:
            raise ValueError(f"Unknown sync http_backend: {http_backend!r}. Expected 'requests' or 'httpx'.")
        self._http_backend = http_backend
        self._inner: SyncTransport | None = None

    def request(self, method: str, url: str, *, params: dict[str, str]) -> dict[str, Any]:
        if self._inner is None:
            self._inner, _ = create_sync_transport(self._http_backend)
        return self._inner.request(method, url, params=params)

    def close(self) -> None:
        inner, self._inner = self._inner, None
        if inner is not None:
            inner.close()
