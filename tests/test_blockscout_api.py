"""Tests for routing Blockscout's own chains through api.blockscout.com.

Chains Blockscout hosts are served through ``api.blockscout.com/{chain_id}/api``,
which requires an API key.  Independently hosted Blockscout instances need no
key and must never be sent one.
"""

from __future__ import annotations

import warnings
from typing import Any

import pytest

from blockparty import FallbackWarning, PoolExhaustedError
from blockparty.backends import BlockscoutBackend, EtherscanBackend
from blockparty.client._transport import TransportHTTPError
from blockparty.client.async_client import AsyncBlockpartyClient
from blockparty.client.sync_client import SyncBlockpartyClient
from blockparty.exceptions import ChainNotSupportedError, ExplorerNotFoundError, InvalidAPIKeyError, RateLimitError
from blockparty.models.registry import ChainEntry, ExplorerInfo
from blockparty.pool._base import ProviderCredential, ProviderSet
from blockparty.ratelimit.registry import RateLimitRegistry
from blockparty.ratelimit.tiers import BlockscoutTier, CustomRateLimit
from blockparty.registry.chain_registry import ChainRegistry
from blockparty.registry.sources import apply_blockscout_api, apply_blockscout_plans

KEY = "proapi_TEST"
PAID_PLANS = ["builder", "business", "pro"]
# A custom tier leaves the plan unknown, so plan-restricted chains are tried
# (and rejected at request time), as with an outdated registry.
ENTERPRISE = CustomRateLimit(rps=50, rpd=1_000_000)
PLAN_402 = (
    '{"error":"Featured chain 8453 requires one of the following plans: Builder, Business, Pro","source":"internal"}'
)
NO_KEY_402 = '{"error":"Proceed with API key or make a X402 payment to continue"}'
ETHERSCAN_FREE_TIER = {
    "status": "0",
    "message": "NOTOK",
    "result": "Free API access is not supported for this chain. Please upgrade your api plan for full chain coverage.",
}
OK = {"status": "1", "message": "OK", "result": "7"}


def _blockscout(base_url: str, hosted_by: str, *, requires_api_key: bool = False) -> ExplorerInfo:
    """A Blockscout explorer as ``fetch_blockscout_chains()`` builds it."""
    return ExplorerInfo(
        type="blockscout",
        api_url=f"{base_url}/api",
        frontend_url=f"{base_url}/",
        hosted_by=hosted_by,
        requires_api_key=requires_api_key,
    )


def _on_api(chain_id: int, site: str, plans_allowed: list[str] | None = None) -> ExplorerInfo:
    """A Blockscout-hosted explorer routed through Blockscout's API."""
    explorer = _blockscout(site, "blockscout")
    explorer.api_url = f"https://api.blockscout.com/{chain_id}/api"
    explorer.requires_api_key = True
    explorer.plans_allowed = plans_allowed
    return explorer


def _etherscan(chain_id: int) -> ExplorerInfo:
    return ExplorerInfo(
        type="etherscan", api_url=f"https://api.etherscan.io/v2/api?chainid={chain_id}", frontend_url="https://x/"
    )


@pytest.fixture
def registry() -> ChainRegistry:
    """Chain 30 is on Blockscout's API, chain 14 is independently hosted,
    chain 1 has Routescan plus Blockscout's API, and chain 8453 has
    Etherscan plus Blockscout's API on paid plans only."""
    routescan_1 = ExplorerInfo(
        type="routescan",
        api_url="https://api.routescan.io/v2/network/mainnet/evm/1/etherscan/api",
        frontend_url="https://routescan.io",
    )
    return ChainRegistry(
        [
            ChainEntry(chain_id=1, name="Ethereum", explorers=[routescan_1, _on_api(1, "https://eth.blockscout.com")]),
            ChainEntry(
                chain_id=14, name="Flare", explorers=[_blockscout("https://flare-explorer.flare.network", "self")]
            ),
            ChainEntry(chain_id=30, name="Rootstock", explorers=[_on_api(30, "https://rootstock.blockscout.com")]),
            ChainEntry(
                chain_id=8453,
                name="Base",
                explorers=[_etherscan(8453), _on_api(8453, "https://base.blockscout.com", PAID_PLANS)],
            ),
        ]
    )


class ScriptedTransport:
    """Async transport serving one outcome (response or exception) per URL substring."""

    def __init__(self, script: dict[str, Any]) -> None:
        self.script = script
        self.calls: list[str] = []

    def _next(self, url: str) -> dict[str, Any]:
        self.calls.append(url)
        outcome = next(v for k, v in self.script.items() if k in url)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def request(self, method: str, url: str, *, params: dict[str, str]) -> dict[str, Any]:
        return self._next(url)

    async def close(self) -> None:
        pass


class ScriptedSyncTransport(ScriptedTransport):
    def request(self, method: str, url: str, *, params: dict[str, str]) -> dict[str, Any]:  # type: ignore[override]
        return self._next(url)

    def close(self) -> None:  # type: ignore[override]
        pass


class TestResolution:
    def test_key_sent_only_to_blockscouts_api(self, registry):
        ps = ProviderSet([ProviderCredential(type="blockscout", api_key=KEY)])
        [hosted] = ps.resolve_for_chain(30, registry)
        [independent] = ps.resolve_for_chain(14, registry)
        assert hosted.api_key == KEY
        assert independent.api_key is None
        assert independent.credential.api_key == KEY  # the credential itself is untouched

    def test_independent_instances_use_the_anonymous_budget(self, registry):
        """Requests without the key don't draw on the key's plan, and its tier doesn't apply to them."""
        rl = RateLimitRegistry()
        ps = ProviderSet(
            [ProviderCredential(type="blockscout", api_key=KEY, tier=BlockscoutTier.PRO)],
            rate_limit_registry=rl,
        )
        [hosted] = ps.resolve_for_chain(30, registry)
        [independent] = ps.resolve_for_chain(14, registry)
        assert independent.budget is not hosted.budget
        assert hosted.budget.rps == BlockscoutTier.PRO.rps
        assert independent.budget.rps == 5  # the default for tier=None
        assert independent.budget is rl.get_or_create("blockscout", None)

    def test_keyless_credential_skipped_where_key_required(self, registry):
        ps = ProviderSet([ProviderCredential(type="routescan"), ProviderCredential(type="blockscout")])
        assert [r.credential.type for r in ps.resolve_for_chain(1, registry)] == ["routescan"]
        assert ps.resolve_for_chain(30, registry) == []
        assert [r.credential.type for r in ps.resolve_for_chain(14, registry)] == ["blockscout"]

    def test_supports_chain_matches_resolution(self, registry):
        keyless = ProviderSet([ProviderCredential(type="blockscout")])
        keyed = ProviderSet([ProviderCredential(type="blockscout", api_key=KEY)])
        assert not keyless.supports_chain(30, registry)
        assert keyed.supports_chain(30, registry)
        assert keyless.supports_chain(14, registry)
        assert keyed.supports_chain(14, registry)


class TestClient:
    async def test_requests_carry_the_key_only_to_blockscouts_api(self, registry, mock_async_transport):
        mock_async_transport.set_response("", {"message": "OK", "result": "7"})
        providers = ProviderSet([ProviderCredential(type="blockscout", api_key=KEY)])
        for chain_id in (30, 14):
            client = AsyncBlockpartyClient(
                chain_id=chain_id, providers=providers, registry=registry, transport=mock_async_transport
            )
            assert (await client.get_balance(address="0xA")).result == "7"

        (_, hosted_url, hosted_params), (_, independent_url, independent_params) = mock_async_transport.calls
        assert hosted_url == "https://api.blockscout.com/30/api"
        assert hosted_params["apikey"] == KEY
        assert independent_url == "https://flare-explorer.flare.network/api"
        assert "apikey" not in independent_params

    def test_missing_key_is_named_in_the_error(self, registry):
        providers = ProviderSet([ProviderCredential(type="blockscout")])
        with pytest.raises(ExplorerNotFoundError) as exc:
            AsyncBlockpartyClient(chain_id=30, providers=providers, registry=registry)
        assert exc.value.reasons == ("the blockscout credential has no API key, which this chain requires",)
        assert str(exc.value) == (
            "No explorer found for chain 30: the blockscout credential has no API key, which this chain requires"
        )

    def test_keyless_auto_resolution_names_the_missing_key(self, registry):
        with pytest.raises(ExplorerNotFoundError) as exc:
            AsyncBlockpartyClient(chain_id=30, registry=registry)  # no key, no explorer type
        assert exc.value.reasons == ("blockscout requires an API key for this chain",)

    def test_keyless_auto_resolution_skips_to_a_keyless_explorer(self, registry):
        """Chain 1 has Routescan and Blockscout's API: without a key, Routescan is picked."""
        client = AsyncBlockpartyClient(chain_id=1, registry=registry)
        assert [rp.credential.type for rp in client._resolved] == ["routescan"]

    def test_no_reason_for_providers_the_chain_lacks(self, registry):
        """A Routescan-only set on a chain without Routescan gets no Blockscout hint."""
        with pytest.raises(ExplorerNotFoundError) as exc:
            AsyncBlockpartyClient(
                chain_id=30, providers=ProviderSet([ProviderCredential(type="routescan")]), registry=registry
            )
        assert exc.value.reasons == ()
        assert str(exc.value) == "No explorer found for chain 30"


class TestApplyBlockscoutApi:
    def test_routes_only_blockscout_hosted_explorers(self):
        entries = [
            ChainEntry(
                chain_id=25,
                name="Cronos",
                explorers=[
                    _blockscout("https://cronos.org/explorer", "self"),
                    _blockscout("https://blockscout.cronos.com", "blockscout"),
                ],
            ),
            ChainEntry(
                chain_id=14, name="Flare", explorers=[_blockscout("https://flare-explorer.flare.network", "self")]
            ),
            ChainEntry(chain_id=4460, name="Orderly", explorers=[_blockscout("https://orderly.example", "blockscout")]),
        ]

        unmatched = apply_blockscout_api(entries, {25, 14, 777})

        independent, hosted = entries[0].explorers
        assert hosted.api_url == "https://api.blockscout.com/25/api"
        assert hosted.requires_api_key is True
        assert hosted.frontend_url == "https://blockscout.cronos.com/"  # the explorer site is unchanged
        assert independent.api_url == "https://cronos.org/explorer/api"
        assert independent.requires_api_key is False
        # Listed but independently hosted: nothing to route, so it's reported.
        assert entries[1].explorers[0].requires_api_key is False
        # Blockscout-hosted but not on its API: left alone.
        assert entries[2].explorers[0].api_url == "https://orderly.example/api"
        assert entries[2].explorers[0].requires_api_key is False
        assert unmatched == {14, 777}


class TestApplyBlockscoutPlans:
    def test_marks_only_explorers_on_blockscouts_api(self):
        entries = [
            ChainEntry(chain_id=8453, name="Base", explorers=[_etherscan(8453), _on_api(8453, "https://base.x")]),
            ChainEntry(chain_id=14, name="Flare", explorers=[_blockscout("https://flare.x", "self")]),
        ]

        unmatched = apply_blockscout_plans(entries, {8453: PAID_PLANS, 14: PAID_PLANS, 999: PAID_PLANS})

        etherscan, blockscout = entries[0].explorers
        assert blockscout.plans_allowed == PAID_PLANS
        assert etherscan.plans_allowed is None
        assert entries[1].explorers[0].plans_allowed is None  # independently hosted: no plans apply
        assert unmatched == {14, 999}


class TestPlanRestrictedChains:
    """The credential's plan (Free unless its tier says otherwise) decides which chains it may use."""

    @pytest.mark.parametrize("tier", [BlockscoutTier.FREE, None])
    def test_free_plan_is_skipped(self, registry, tier):
        """No tier means the Free plan."""
        ps = ProviderSet(
            [
                ProviderCredential(type="blockscout", api_key=KEY, tier=tier),
                ProviderCredential(type="etherscan", api_key="ES"),
            ]
        )
        assert [r.credential.type for r in ps.resolve_for_chain(8453, registry)] == ["etherscan"]
        assert [r.credential.type for r in ps.resolve_for_chain(1, registry)] == ["blockscout"]  # unrestricted

    @pytest.mark.parametrize("tier", [BlockscoutTier.BUILDER, BlockscoutTier.PRO, CustomRateLimit(rps=9, rpd=9)])
    def test_allowed_or_unknown_plan_is_used(self, registry, tier):
        """Paid plans may use the chain; with a CustomRateLimit the plan is unknown, so it's tried."""
        ps = ProviderSet([ProviderCredential(type="blockscout", api_key=KEY, tier=tier)])
        assert [r.credential.type for r in ps.resolve_for_chain(8453, registry)] == ["blockscout"]
        assert ps.supports_chain(8453, registry)

    def test_supports_chain_matches_resolution(self, registry):
        free = ProviderSet([ProviderCredential(type="blockscout", api_key=KEY)])
        assert not free.supports_chain(8453, registry)
        assert free.supports_chain(30, registry)

    def test_error_names_the_plan(self, registry):
        with pytest.raises(ExplorerNotFoundError) as exc:
            AsyncBlockpartyClient(
                chain_id=8453,
                explorer_type="blockscout",
                api_key=KEY,
                tier=BlockscoutTier.FREE,
                registry=registry,
            )
        assert exc.value.reasons == (
            "the blockscout credential's Free plan doesn't cover this chain (needs Builder, Business or Pro)",
        )

    def test_error_says_when_free_is_assumed(self, registry):
        with pytest.raises(ExplorerNotFoundError) as exc:
            AsyncBlockpartyClient(chain_id=8453, explorer_type="blockscout", api_key=KEY, registry=registry)
        assert exc.value.reasons == (
            "the blockscout credential has no tier, so its plan is taken to be Free, "
            "which doesn't cover this chain (needs Builder, Business or Pro)",
        )


class TestClassifyHttpError:
    def test_plan_restricted_chain_becomes_chain_not_supported(self):
        original = TransportHTTPError(402, PLAN_402)
        err = BlockscoutBackend().classify_http_error(original)
        assert isinstance(err, ChainNotSupportedError)
        assert (
            str(err)
            == "Explorer API error: Featured chain 8453 requires one of the following plans: Builder, Business, Pro"
        )
        assert err.__cause__ is original

    @pytest.mark.parametrize(
        ("status", "body", "expected_type", "expected_message"),
        [
            (401, '{"error":"Unauthorized"}', InvalidAPIKeyError, "HTTP 401: Unauthorized"),
            (402, NO_KEY_402, InvalidAPIKeyError, "HTTP 402: Proceed with API key or make a X402 payment to continue"),
            (429, '{"error":"Too Many Requests"}', RateLimitError, "HTTP 429: Too Many Requests"),
            (429, "", RateLimitError, "HTTP 429: Too Many Requests"),
            (429, "<html>slow down</html>", RateLimitError, "HTTP 429: <html>slow down</html>"),
        ],
    )
    def test_auth_and_rate_limit_errors_are_typed(self, status, body, expected_type, expected_message):
        original = TransportHTTPError(status, body)
        err = BlockscoutBackend().classify_http_error(original)
        assert type(err) is expected_type
        assert err.api_message == expected_message
        assert err.__cause__ is original

    @pytest.mark.parametrize(
        "error",
        [
            TransportHTTPError(500, PLAN_402),
            TransportHTTPError(402, '{"error":"Endpoint /api/v2/x requires one of the following plans: Pro"}'),
            TransportHTTPError(403, "<html>Just a moment...</html>"),
        ],
    )
    def test_other_errors_are_unchanged(self, error):
        assert BlockscoutBackend().classify_http_error(error) is error

    async def test_bad_key_falls_back_with_auth_warning(self, registry):
        from blockparty import AuthFallbackWarning

        transport = ScriptedTransport(
            {
                "blockscout": TransportHTTPError(401, '{"error":"Unauthorized"}'),
                "routescan": {"status": "1", "message": "OK", "result": "7"},
            }
        )
        providers = ProviderSet(
            [ProviderCredential(type="blockscout", api_key=KEY), ProviderCredential(type="routescan")]
        )
        client = AsyncBlockpartyClient(chain_id=1, providers=providers, registry=registry, transport=transport)
        with pytest.warns(AuthFallbackWarning, match="HTTP 401: Unauthorized"):
            assert (await client.get_balance(address="0xA")).provider == "routescan"

    def test_default_is_unchanged(self):
        error = TransportHTTPError(402, PLAN_402)
        assert EtherscanBackend().classify_http_error(error) is error


def _fallback_warnings(caught: list[warnings.WarningMessage]) -> list[str]:
    return [str(w.message) for w in caught if issubclass(w.category, FallbackWarning)]


class TestUnavailableProvidersAreRemembered:
    """After a plan rejects the chain, the client stops asking (no request, no warning)."""

    async def test_blockscout_402_falls_back_then_is_skipped(self, registry):
        transport = ScriptedTransport({"blockscout": TransportHTTPError(402, PLAN_402), "etherscan": OK})
        providers = ProviderSet(
            [
                ProviderCredential(type="blockscout", api_key=KEY, tier=ENTERPRISE),
                ProviderCredential(type="etherscan", api_key="ES"),
            ]
        )
        client = AsyncBlockpartyClient(chain_id=8453, providers=providers, registry=registry, transport=transport)

        with warnings.catch_warnings(record=True) as first:
            warnings.simplefilter("always")
            assert (await client.get_balance(address="0xA")).provider == "etherscan"
        with warnings.catch_warnings(record=True) as second:
            warnings.simplefilter("always")
            assert (await client.get_balance(address="0xB")).provider == "etherscan"

        assert transport.calls == [
            "https://api.blockscout.com/8453/api",
            "https://api.etherscan.io/v2/api?chainid=8453",
            "https://api.etherscan.io/v2/api?chainid=8453",
        ]
        assert len(_fallback_warnings(first)) == 1
        assert "Featured chain 8453 requires" in _fallback_warnings(first)[0]
        assert _fallback_warnings(second) == []

    async def test_single_provider_keeps_raising_without_requests(self, registry):
        transport = ScriptedTransport({"blockscout": TransportHTTPError(402, PLAN_402)})
        client = AsyncBlockpartyClient(
            chain_id=8453,
            explorer_type="blockscout",
            api_key=KEY,
            tier=ENTERPRISE,
            registry=registry,
            transport=transport,
        )
        for address in ("0xA", "0xB"):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                with pytest.raises(PoolExhaustedError) as exc:
                    await client.get_balance(address=address)
            [(provider, error)] = exc.value.provider_errors
            assert provider == "blockscout"
            assert isinstance(error, ChainNotSupportedError)
        assert len(transport.calls) == 1  # retries and later calls reuse the remembered error

    async def test_etherscan_free_tier_is_remembered_too(self, registry):
        transport = ScriptedTransport({"etherscan": ETHERSCAN_FREE_TIER, "blockscout": OK})
        providers = ProviderSet(
            [
                ProviderCredential(type="etherscan", api_key="ES"),
                ProviderCredential(type="blockscout", api_key=KEY, tier=BlockscoutTier.BUILDER),
            ]
        )
        client = AsyncBlockpartyClient(chain_id=8453, providers=providers, registry=registry, transport=transport)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            for address in ("0xA", "0xB"):
                assert (await client.get_balance(address=address)).provider == "blockscout"
        assert [url for url in transport.calls if "etherscan" in url] == [
            "https://api.etherscan.io/v2/api?chainid=8453"
        ]

    def test_sync_client_skips_too(self, registry):
        transport = ScriptedSyncTransport({"blockscout": TransportHTTPError(402, PLAN_402), "etherscan": OK})
        providers = ProviderSet(
            [
                ProviderCredential(type="blockscout", api_key=KEY, tier=ENTERPRISE),
                ProviderCredential(type="etherscan", api_key="ES"),
            ]
        )
        client = SyncBlockpartyClient(chain_id=8453, providers=providers, registry=registry, transport=transport)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            client.get_balance(address="0xA")
            client.get_balance(address="0xB")
        assert sum("blockscout" in url for url in transport.calls) == 1


class TestBundledRegistry:
    def test_blockscout_api_chains_are_marked(self):
        """Guards against a stale or partial regeneration of chains.json."""
        registry = ChainRegistry.load()
        eth = registry.get_explorer(1, "blockscout")
        assert eth.api_url == "https://api.blockscout.com/1/api"
        assert eth.requires_api_key is True
        assert eth.plans_allowed is None
        assert registry.get_explorer(8453, "blockscout").plans_allowed == PAID_PLANS

        for entry in registry.list_chains():
            for explorer in entry.explorers:
                on_api = explorer.api_url.startswith("https://api.blockscout.com/")
                if explorer.type == "blockscout":
                    assert explorer.requires_api_key is on_api, (entry.chain_id, explorer.api_url)
                else:
                    assert explorer.requires_api_key is None
                if explorer.plans_allowed is not None:
                    assert on_api and explorer.plans_allowed, (entry.chain_id, explorer.plans_allowed)
