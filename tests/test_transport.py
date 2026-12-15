"""Tests for blockparty.client._transport."""

from __future__ import annotations

import pytest

from blockparty.client._transport import (
    DEFAULT_TIMEOUT,
    AiohttpTransport,
    HttpxAsyncTransport,
    HttpxSyncTransport,
    LazyAsyncTransport,
    LazySyncTransport,
    RequestsTransport,
    TransportConnectionError,
    TransportError,
    TransportHTTPError,
    TransportTimeout,
    create_async_transport,
    create_sync_transport,
    wrap_async_transport,
    wrap_sync_transport,
)
from blockparty.client.async_client import AsyncBlockpartyClient
from blockparty.client.sync_client import SyncBlockpartyClient
from blockparty.registry.chain_registry import ChainRegistry


class TestTransportExceptions:
    def test_hierarchy(self):
        assert issubclass(TransportTimeout, TransportError)
        assert issubclass(TransportConnectionError, TransportError)
        assert issubclass(TransportHTTPError, TransportError)

    def test_http_error_has_status_code(self):
        err = TransportHTTPError(429, "Too Many Requests")
        assert err.status_code == 429


class TestWrapTransport:
    def test_unknown_async_raises(self):
        with pytest.raises(TypeError, match="Unsupported async"):
            wrap_async_transport("not a session")

    def test_unknown_sync_raises(self):
        with pytest.raises(TypeError, match="Unsupported sync"):
            wrap_sync_transport("not a session")

    def test_protocol_conforming_async_passthrough(self, mock_async_transport):
        assert wrap_async_transport(mock_async_transport) is mock_async_transport

    def test_protocol_conforming_sync_passthrough(self, mock_sync_transport):
        assert wrap_sync_transport(mock_sync_transport) is mock_sync_transport


class TestCreateTransport:
    @pytest.mark.asyncio
    async def test_create_async_aiohttp(self):
        transport, owns = create_async_transport("aiohttp")
        assert owns is True
        await transport.close()

    def test_create_sync_requests(self):
        transport, owns = create_sync_transport("requests")
        assert owns is True
        transport.close()

    def test_invalid_async_backend_raises(self):
        with pytest.raises(ValueError, match="Unknown async"):
            create_async_transport("nonexistent")

    def test_invalid_sync_backend_raises(self):
        with pytest.raises(ValueError, match="Unknown sync"):
            create_sync_transport("nonexistent")


# ---------------------------------------------------------------------------
# Real library sessions — wrapped by concrete type, exercised end-to-end
# ---------------------------------------------------------------------------

_OK = b'{"status": "1", "message": "OK", "result": "42"}'


def _httpx_handler(status: int, body: bytes):
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body)

    return httpx.MockTransport(handler)


class _RequestsAdapter:
    """Minimal requests adapter that records kwargs and serves a canned body."""

    def __init__(self, status: int = 200, body: bytes = _OK) -> None:
        self.status, self.body, self.sent = status, body, []

    def send(self, request, **kwargs):
        import requests

        self.sent.append(kwargs)
        resp = requests.Response()
        resp.status_code, resp._content, resp.url, resp.request = self.status, self.body, request.url, request
        return resp

    def close(self) -> None:
        pass


def _requests_session(adapter: _RequestsAdapter):
    import requests

    session = requests.Session()
    session.mount("https://", adapter)
    return session


class TestWrapRealSessions:
    """Library sessions structurally match the transport protocols (they have
    ``request`` and ``close``), so they must be matched by concrete type first."""

    def test_requests_session_is_wrapped(self):
        assert isinstance(wrap_sync_transport(_requests_session(_RequestsAdapter())), RequestsTransport)

    def test_httpx_client_is_wrapped(self):
        import httpx

        with httpx.Client() as client:
            assert isinstance(wrap_sync_transport(client), HttpxSyncTransport)

    async def test_aiohttp_session_is_wrapped(self):
        import aiohttp

        async with aiohttp.ClientSession() as session:
            assert isinstance(wrap_async_transport(session), AiohttpTransport)

    async def test_httpx_async_client_is_wrapped(self):
        import httpx

        async with httpx.AsyncClient() as client:
            assert isinstance(wrap_async_transport(client), HttpxAsyncTransport)

    def test_sync_client_with_requests_session(self, mock_registry):
        session = _requests_session(_RequestsAdapter())
        with SyncBlockpartyClient(chain_id=1, registry=mock_registry, transport=session) as client:
            assert client.get_balance(address="0xABC").result == "42"

    def test_sync_client_with_httpx_client(self, mock_registry):
        import httpx

        with httpx.Client(transport=_httpx_handler(200, _OK)) as http:
            client = SyncBlockpartyClient(chain_id=1, registry=mock_registry, transport=http)
            assert client.get_balance(address="0xABC").result == "42"

    async def test_async_client_with_httpx_async_client(self, mock_registry):
        import httpx

        async with httpx.AsyncClient(transport=_httpx_handler(200, _OK)) as http:
            client = AsyncBlockpartyClient(chain_id=1, registry=mock_registry, transport=http)
            assert (await client.get_balance(address="0xABC")).result == "42"

    async def test_async_client_with_aiohttp_session(self, mock_registry):
        import aiohttp
        from aiohttp import web

        async def handler(request: web.Request) -> web.Response:
            return web.Response(body=_OK, content_type="application/json")

        app = web.Application()
        app.router.add_get("/api", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        try:
            entry = mock_registry.get(1).model_copy(deep=True)
            entry.explorers[0].api_url = f"http://127.0.0.1:{port}/api"
            registry = ChainRegistry([entry])
            async with aiohttp.ClientSession() as session:
                client = AsyncBlockpartyClient(chain_id=1, api_key="K", registry=registry, transport=session)
                assert (await client.get_balance(address="0xABC")).result == "42"
        finally:
            await runner.cleanup()


class TestResponseDecoding:
    @pytest.mark.parametrize(
        ("status", "body", "error", "match"),
        [
            (503, b"Service Unavailable", TransportHTTPError, "HTTP 503"),
            (200, b"<html>Just a moment...</html>", TransportError, "Invalid JSON"),
            (200, b"[1, 2]", TransportError, "Expected a JSON object"),
        ],
    )
    def test_bad_responses_become_transport_errors(self, status, body, error, match):
        import httpx

        with httpx.Client(transport=_httpx_handler(status, body)) as http:
            with pytest.raises(error, match=match):
                HttpxSyncTransport(http).request("GET", "https://x.test/api", params={})

    async def test_bad_json_async(self):
        import httpx

        async with httpx.AsyncClient(transport=_httpx_handler(200, b"not json")) as http:
            with pytest.raises(TransportError, match="Invalid JSON"):
                await HttpxAsyncTransport(http).request("GET", "https://x.test/api", params={})


class TestTimeouts:
    def test_owned_requests_transport_sets_timeout(self):
        transport, _ = create_sync_transport("requests")
        adapter = _RequestsAdapter()
        transport._session.mount("https://", adapter)
        transport.request("GET", "https://x.test/api", params={})
        assert adapter.sent[0]["timeout"] == DEFAULT_TIMEOUT
        transport.close()

    def test_user_requests_session_is_left_alone(self):
        adapter = _RequestsAdapter()
        wrap_sync_transport(_requests_session(adapter)).request("GET", "https://x.test/api", params={})
        assert adapter.sent[0]["timeout"] is None

    def test_owned_httpx_client_sets_timeout(self):
        transport, _ = create_sync_transport("httpx")
        assert transport._client.timeout.read == DEFAULT_TIMEOUT
        transport.close()


class TestLazyTransports:
    def test_invalid_backend_fails_fast(self):
        with pytest.raises(ValueError, match="Unknown async"):
            LazyAsyncTransport("requests")
        with pytest.raises(ValueError, match="Unknown sync"):
            LazySyncTransport("aiohttp")

    async def test_close_before_use_is_noop(self):
        await LazyAsyncTransport().close()
        LazySyncTransport().close()

    def test_session_created_on_first_request_and_reopened_after_close(self, monkeypatch):
        created = []

        def fake_create(http_backend):
            created.append(http_backend)
            return _StubSyncTransport(), True

        monkeypatch.setattr("blockparty.client._transport.create_sync_transport", fake_create)
        lazy = LazySyncTransport("httpx")
        assert created == []
        lazy.request("GET", "u", params={})
        lazy.request("GET", "u", params={})
        assert created == ["httpx"]
        lazy.close()
        lazy.request("GET", "u", params={})
        assert created == ["httpx", "httpx"]


class _StubSyncTransport:
    def request(self, method, url, *, params):
        return {}

    def close(self):
        pass
