"""Round-based retry: back off only when *every* provider failed transiently."""

from __future__ import annotations

from typing import Any

import pytest

from blockparty import (
    AsyncBlockpartyClient,
    AsyncBlockpartyPool,
    FallbackWarning,
    PoolExhaustedError,
    ProviderCredential,
    ProviderSet,
    RateLimitError,
    RetryConfig,
    RetryWarning,
    SyncBlockpartyClient,
)
from blockparty.client._transport import (
    TransportConnectionError,
    TransportError,
    TransportHTTPError,
    TransportTimeout,
)
from blockparty.exceptions import ChainNotSupportedError, ExplorerAPIError, InvalidAPIKeyError

OK = {"status": "1", "message": "OK", "result": "42"}
RATE_LIMITED = {"status": "0", "message": "NOTOK", "result": "Max rate limit reached"}
BAD_KEY = {"status": "0", "message": "NOTOK", "result": "Invalid API Key"}

# No real sleeping in tests: zero backoff, no jitter.
INSTANT = RetryConfig(max_retries=2, backoff_base=0, jitter_factor=0)


class ScriptedTransport:
    """Serves a scripted sequence of outcomes per URL substring.

    Each outcome is a response dict or an exception to raise; the last
    outcome repeats once the script runs out.
    """

    def __init__(self, script: dict[str, list[Any]]) -> None:
        self.script = {k: list(v) for k, v in script.items()}
        self.calls: list[str] = []

    def _next(self, url: str) -> dict[str, Any]:
        self.calls.append(url)
        for pattern, outcomes in self.script.items():
            if pattern in url:
                outcome = outcomes.pop(0) if len(outcomes) > 1 else outcomes[0]
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
        raise AssertionError(f"unscripted URL {url}")

    async def request(self, method: str, url: str, *, params: dict[str, str]) -> dict[str, Any]:
        return self._next(url)

    async def close(self) -> None:
        pass


class ScriptedSyncTransport(ScriptedTransport):
    def request(self, method: str, url: str, *, params: dict[str, str]) -> dict[str, Any]:  # type: ignore[override]
        return self._next(url)

    def close(self) -> None:  # type: ignore[override]
        pass


def _providers(*types: str) -> ProviderSet:
    return ProviderSet([ProviderCredential(type=t, api_key="K" if t == "etherscan" else None) for t in types])


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


class TestShouldRetry:
    @pytest.mark.parametrize(
        "error",
        [
            TransportTimeout("t"),
            TransportConnectionError("reset"),
            TransportHTTPError(429),
            TransportHTTPError(503),
            RateLimitError("NOTOK", "Max rate limit reached"),
        ],
    )
    def test_transient(self, error):
        assert RetryConfig().should_retry(error)

    @pytest.mark.parametrize(
        "error",
        [
            TransportHTTPError(404),
            TransportError("Invalid JSON response"),
            InvalidAPIKeyError("NOTOK", "Invalid API Key"),
            ChainNotSupportedError("NOTOK", "not supported for this chain"),
            ExplorerAPIError("NOTOK", "Error!"),
            ValueError("validation"),
        ],
    )
    def test_permanent(self, error):
        assert not RetryConfig().should_retry(error)

    def test_custom_statuses(self):
        assert RetryConfig(retryable_statuses=frozenset({418})).should_retry(TransportHTTPError(418))

    @pytest.mark.parametrize("kwargs", [{"max_retries": -1}, {"jitter_factor": 1.5}, {"backoff_base": -1}])
    def test_invalid_config(self, kwargs):
        with pytest.raises(ValueError):
            RetryConfig(**kwargs)

    def test_default_worst_case_is_about_three_seconds(self):
        cfg = RetryConfig()
        assert cfg.max_retries == 2
        worst = sum(cfg.backoff_base * cfg.backoff_multiplier**i for i in range(cfg.max_retries))
        assert worst * (1 + cfg.jitter_factor) <= 3.75


# ---------------------------------------------------------------------------
# Client behaviour
# ---------------------------------------------------------------------------


class TestRetryRounds:
    async def test_single_provider_retries_then_succeeds(self, mock_registry):
        transport = ScriptedTransport({"etherscan.io": [TransportHTTPError(503), TransportTimeout("t"), OK]})
        client = AsyncBlockpartyClient(
            chain_id=1, providers=_providers("etherscan"), registry=mock_registry, transport=transport, retry=INSTANT
        )
        with pytest.warns(FallbackWarning) as record:
            resp = await client.get_balance(address="0xA")
        assert resp.result == "42"
        assert len(transport.calls) == 3
        assert sum(issubclass(w.category, RetryWarning) for w in record) == 2

    async def test_fallback_success_does_not_retry(self, mock_registry):
        transport = ScriptedTransport({"etherscan.io": [TransportHTTPError(503)], "routescan.io": [OK]})
        client = AsyncBlockpartyClient(
            chain_id=1,
            providers=_providers("etherscan", "routescan"),
            registry=mock_registry,
            transport=transport,
            retry=INSTANT,
        )
        with pytest.warns(FallbackWarning) as record:
            await client.get_balance(address="0xA")
        assert len(transport.calls) == 2
        assert not any(issubclass(w.category, RetryWarning) for w in record)

    async def test_rounds_retry_every_provider_in_order(self, mock_registry):
        transport = ScriptedTransport(
            {"etherscan.io": [RATE_LIMITED, RATE_LIMITED, OK], "routescan.io": [TransportConnectionError("reset")]}
        )
        client = AsyncBlockpartyClient(
            chain_id=1,
            providers=_providers("etherscan", "routescan"),
            registry=mock_registry,
            transport=transport,
            retry=INSTANT,
        )
        with pytest.warns(FallbackWarning):
            resp = await client.get_balance(address="0xA")
        assert resp.provider == "etherscan"
        # round 1: ES, RS; round 2: ES, RS; round 3: ES succeeds
        assert ["etherscan" if "etherscan.io" in u else "routescan" for u in transport.calls] == [
            "etherscan",
            "routescan",
            "etherscan",
            "routescan",
            "etherscan",
        ]

    async def test_gives_up_after_max_retries(self, mock_registry):
        transport = ScriptedTransport({"etherscan.io": [RATE_LIMITED], "routescan.io": [TransportHTTPError(502)]})
        client = AsyncBlockpartyClient(
            chain_id=1,
            providers=_providers("etherscan", "routescan"),
            registry=mock_registry,
            transport=transport,
            retry=INSTANT,
        )
        with pytest.warns(FallbackWarning), pytest.raises(PoolExhaustedError) as exc_info:
            await client.get_balance(address="0xA")
        assert len(transport.calls) == 2 * (INSTANT.max_retries + 1)
        assert len(exc_info.value.provider_errors) == 6  # every attempt is reported

    async def test_permanent_failure_in_round_stops_retrying(self, mock_registry):
        transport = ScriptedTransport({"etherscan.io": [BAD_KEY], "routescan.io": [TransportHTTPError(503)]})
        client = AsyncBlockpartyClient(
            chain_id=1,
            providers=_providers("etherscan", "routescan"),
            registry=mock_registry,
            transport=transport,
            retry=INSTANT,
        )
        with pytest.warns(FallbackWarning), pytest.raises(PoolExhaustedError):
            await client.get_balance(address="0xA")
        assert len(transport.calls) == 2  # one round only

    async def test_retry_none_disables(self, mock_registry):
        transport = ScriptedTransport({"etherscan.io": [TransportHTTPError(503), OK]})
        client = AsyncBlockpartyClient(
            chain_id=1, providers=_providers("etherscan"), registry=mock_registry, transport=transport, retry=None
        )
        with pytest.warns(FallbackWarning), pytest.raises(PoolExhaustedError):
            await client.get_balance(address="0xA")
        assert len(transport.calls) == 1

    async def test_retries_respect_rate_limit_budget(self, mock_registry, monkeypatch):
        from blockparty.ratelimit.budget import RateLimitBudget

        acquired = []

        async def counting_acquire(self):
            acquired.append(self)

        monkeypatch.setattr(RateLimitBudget, "acquire", counting_acquire)
        transport = ScriptedTransport({"etherscan.io": [TransportTimeout("t"), OK]})
        client = AsyncBlockpartyClient(
            chain_id=1, providers=_providers("etherscan"), registry=mock_registry, transport=transport, retry=INSTANT
        )
        with pytest.warns(FallbackWarning) as record:
            await client.get_balance(address="0xA")
        assert any(issubclass(w.category, RetryWarning) for w in record)
        assert len(acquired) == 2  # every attempt, including the retry, takes a token


class TestSyncRetry:
    def test_sleeps_for_backoff_delay(self, mock_registry, monkeypatch):
        slept: list[float] = []
        monkeypatch.setattr("blockparty.client.sync_client.time.sleep", slept.append)
        cfg = RetryConfig(max_retries=3, backoff_base=0.5, jitter_factor=0)
        transport = ScriptedSyncTransport({"etherscan.io": [TransportHTTPError(503)] * 3 + [OK]})
        client = SyncBlockpartyClient(
            chain_id=1, providers=_providers("etherscan"), registry=mock_registry, transport=transport, retry=cfg
        )
        with pytest.warns(FallbackWarning) as record:
            assert client.get_balance(address="0xA").result == "42"
        assert sum(issubclass(w.category, RetryWarning) for w in record) == 3
        assert slept == [0.5, 1.0, 2.0]

    def test_default_is_on(self, mock_registry):
        transport = ScriptedSyncTransport({"etherscan.io": [OK]})
        client = SyncBlockpartyClient(chain_id=1, registry=mock_registry, transport=transport)
        assert client._retry == RetryConfig()


class TestPoolRetry:
    async def test_pool_passes_retry_to_clients(self, mock_registry):
        cfg = RetryConfig(max_retries=5)
        pool = AsyncBlockpartyPool([ProviderCredential(type="blockscout")], registry=mock_registry, retry=cfg)
        assert pool.get_client(1)._retry is cfg
        assert (
            AsyncBlockpartyPool([ProviderCredential(type="blockscout")], registry=mock_registry, retry=None)
            .get_client(1)
            ._retry
            is None
        )
