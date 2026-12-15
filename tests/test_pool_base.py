"""Tests for blockparty.pool._base — ProviderSet, credentials, fallback."""

from __future__ import annotations

import pytest

from blockparty.exceptions import (
    ChainNotFoundError,
    ExplorerAPIError,
    InvalidAddressError,
    InvalidAPIKeyError,
    PremiumEndpointError,
    RateLimitError,
)
from blockparty.pool._base import (
    ProviderCredential,
    ProviderSet,
    is_auth_error,
    is_fallback_eligible,
)
from blockparty.ratelimit.tiers import EtherscanTier


class TestProviderCredential:
    def test_matches_all_chains_when_none(self):
        pc = ProviderCredential(type="etherscan")
        assert pc.matches_chain(1)
        assert pc.matches_chain(999999)

    def test_matches_only_specified_chains(self):
        pc = ProviderCredential(type="etherscan", chain_ids=frozenset({8453, 10}))
        assert pc.matches_chain(8453)
        assert not pc.matches_chain(1)


class TestProviderSet:
    def test_resolve_returns_all_matching(self, mock_registry):
        ps = ProviderSet(
            [
                ProviderCredential(type="etherscan", api_key="K", tier=EtherscanTier.FREE),
                ProviderCredential(type="routescan"),
                ProviderCredential(type="blockscout"),
            ]
        )
        resolved = ps.resolve_for_chain(1, mock_registry)
        assert len(resolved) == 3
        assert [r.credential.type for r in resolved] == ["etherscan", "routescan", "blockscout"]

    def test_resolve_filters_unavailable_explorers(self, mock_registry):
        """Chain 999 only has blockscout."""
        ps = ProviderSet(
            [
                ProviderCredential(type="etherscan", api_key="K"),
                ProviderCredential(type="blockscout"),
            ]
        )
        resolved = ps.resolve_for_chain(999, mock_registry)
        assert len(resolved) == 1
        assert resolved[0].credential.type == "blockscout"

    def test_resolve_filters_by_chain_ids(self, mock_registry):
        ps = ProviderSet(
            [
                ProviderCredential(type="etherscan", api_key="PREMIUM", chain_ids=frozenset({8453})),
                ProviderCredential(type="etherscan", api_key="FREE"),
            ]
        )
        assert len(ps.resolve_for_chain(8453, mock_registry)) == 2
        resolved_1 = ps.resolve_for_chain(1, mock_registry)
        assert len(resolved_1) == 1
        assert resolved_1[0].credential.api_key == "FREE"

    def test_shared_budgets_across_chains(self, mock_registry):
        ps = ProviderSet(
            [
                ProviderCredential(type="etherscan", api_key="SHARED", tier=EtherscanTier.STANDARD),
            ]
        )
        b1 = ps.resolve_for_chain(1, mock_registry)[0].budget
        b8453 = ps.resolve_for_chain(8453, mock_registry)[0].budget
        assert b1 is b8453

    def test_different_keys_get_different_budgets(self, mock_registry):
        ps = ProviderSet(
            [
                ProviderCredential(type="etherscan", api_key="KEY_A"),
                ProviderCredential(type="etherscan", api_key="KEY_B"),
            ]
        )
        resolved = ps.resolve_for_chain(1, mock_registry)
        assert resolved[0].budget is not resolved[1].budget

    def test_from_single_with_explicit_type(self, mock_registry):
        ps = ProviderSet.from_single("etherscan", "KEY", EtherscanTier.FREE, 1, mock_registry)
        assert len(ps) == 1

    def test_from_single_auto_resolves_with_key(self, mock_registry):
        ps = ProviderSet.from_single(None, "KEY", None, 1, mock_registry)
        resolved = ps.resolve_for_chain(1, mock_registry)
        assert resolved[0].credential.type == "etherscan"

    def test_from_single_auto_resolves_without_key(self, mock_registry):
        """Without a key, Etherscan (which requires one) is passed over."""
        ps = ProviderSet.from_single(None, None, None, 1, mock_registry)
        resolved = ps.resolve_for_chain(1, mock_registry)
        assert [r.credential.type for r in resolved] == ["routescan"]

    def test_from_single_without_key_and_no_keyless_explorer_raises(self):
        from blockparty.exceptions import ExplorerNotFoundError
        from blockparty.models.registry import ChainEntry, ExplorerInfo
        from blockparty.registry.chain_registry import ChainRegistry

        registry = ChainRegistry(
            [
                ChainEntry(
                    chain_id=5,
                    name="X",
                    explorers=[
                        ExplorerInfo(type="etherscan", api_url="https://e/api", frontend_url="https://e/"),
                        ExplorerInfo(
                            type="blockscout",
                            api_url="https://api.blockscout.com/5/api",
                            frontend_url="https://b/",
                            requires_api_key=True,
                        ),
                    ],
                )
            ]
        )
        with pytest.raises(ExplorerNotFoundError) as exc:
            ProviderSet.from_single(None, None, None, 5, registry)
        assert exc.value.reasons == (
            "etherscan requires an API key for this chain",
            "blockscout requires an API key for this chain",
        )
        # With a key, Etherscan is preferred as before.
        assert ProviderSet.from_single(None, "K", None, 5, registry).resolve_for_chain(5, registry)[0].api_key == "K"

    def test_unknown_chain_raises(self, mock_registry):
        ps = ProviderSet([ProviderCredential(type="etherscan")])
        with pytest.raises(ChainNotFoundError):
            ps.resolve_for_chain(999999, mock_registry)

    def test_supports_chain_true(self, mock_registry):
        ps = ProviderSet(
            [
                ProviderCredential(type="etherscan", api_key="K"),
                ProviderCredential(type="blockscout"),
            ]
        )
        assert ps.supports_chain(1, mock_registry) is True

    def test_supports_chain_false_not_in_registry(self, mock_registry):
        ps = ProviderSet([ProviderCredential(type="etherscan")])
        assert ps.supports_chain(999999, mock_registry) is False

    def test_supports_chain_false_no_matching_provider(self, mock_registry):
        """Chain 999 only has blockscout, but we only have etherscan."""
        ps = ProviderSet([ProviderCredential(type="etherscan", api_key="K")])
        assert ps.supports_chain(999, mock_registry) is False

    def test_supports_chain_respects_chain_ids(self, mock_registry):
        ps = ProviderSet(
            [
                ProviderCredential(type="etherscan", api_key="K", chain_ids=frozenset({8453})),
            ]
        )
        assert ps.supports_chain(8453, mock_registry) is True
        assert ps.supports_chain(1, mock_registry) is False


class TestFallbackClassification:
    @pytest.mark.parametrize(
        "error, expected",
        [
            (RateLimitError("rate limited"), True),
            (InvalidAPIKeyError("bad key"), True),
            (ExplorerAPIError("unknown"), True),
            (ConnectionError("timeout"), True),
            (InvalidAddressError("bad addr"), False),
            (PremiumEndpointError("pro only"), False),
        ],
    )
    def test_fallback_eligibility(self, error, expected):
        assert is_fallback_eligible(error) is expected

    def test_auth_error_detected(self):
        assert is_auth_error(InvalidAPIKeyError("bad key"))
        assert not is_auth_error(RateLimitError("rate limited"))


class TestSharedRateLimitRegistry:
    def test_empty_registry_is_shared(self, mock_registry):
        """A fresh (empty, so falsy) RateLimitRegistry must be used, not replaced."""
        from blockparty.ratelimit.registry import RateLimitRegistry

        rl = RateLimitRegistry()
        a = ProviderSet([ProviderCredential(type="etherscan", api_key="K")], rate_limit_registry=rl)
        b = ProviderSet([ProviderCredential(type="etherscan", api_key="K")], rate_limit_registry=rl)
        assert a.rate_limit_registry is rl
        assert a.resolve_for_chain(1, mock_registry)[0].budget is b.resolve_for_chain(8453, mock_registry)[0].budget


class TestSupportsChainRegistry:
    def test_empty_registry_is_respected(self):
        """An explicitly passed empty registry must not fall back to the bundled one."""
        from blockparty.registry.chain_registry import ChainRegistry

        ps = ProviderSet([ProviderCredential(type="etherscan")])
        assert ps.supports_chain(1)  # bundled registry
        assert not ps.supports_chain(1, ChainRegistry([]))


class TestPoolSharedTransport:
    async def test_clients_share_one_owned_transport(self, mock_registry):
        from blockparty.client._transport import LazyAsyncTransport
        from blockparty.pool.async_pool import AsyncBlockpartyPool

        pool = AsyncBlockpartyPool([ProviderCredential(type="blockscout")], registry=mock_registry)
        a, b = pool.get_client(1), pool.get_client(8453)
        assert isinstance(pool._transport, LazyAsyncTransport)
        assert a._transport is b._transport is pool._transport
        assert not a._owns_transport and pool._owns_transport

    async def test_user_transport_shared_and_not_closed(self, mock_registry, mock_async_transport):
        from blockparty.pool.async_pool import AsyncBlockpartyPool

        mock_async_transport.set_response("blockscout.com", {"message": "OK", "result": "7"})
        async with AsyncBlockpartyPool(
            [ProviderCredential(type="blockscout")], registry=mock_registry, transport=mock_async_transport
        ) as pool:
            assert (await pool.get_balance(1, "0xA")).result == "7"
            assert (await pool.get_balance(8453, "0xA")).result == "7"
        assert len(mock_async_transport.calls) == 2
        assert not mock_async_transport.closed

    def test_sync_pool_close_releases_owned_transport(self, mock_registry, monkeypatch):
        from blockparty.pool.sync_pool import SyncBlockpartyPool

        closed = []

        class _Stub:
            def request(self, method, url, *, params):
                return {"message": "OK", "result": "1"}

            def close(self):
                closed.append(True)

        monkeypatch.setattr("blockparty.client._transport.create_sync_transport", lambda backend: (_Stub(), True))
        with SyncBlockpartyPool([ProviderCredential(type="blockscout")], registry=mock_registry) as pool:
            pool.get_balance(1, "0xA")
            pool.get_balance(42161, "0xA")
        assert closed == [True]  # one shared session, closed once
