"""Shared pool logic: credentials, provider sets, fallback, and pool base class.

:class:`ProviderCredential` defines a single provider + key + tier.
:class:`ProviderSet` holds an ordered list of credentials with a shared
:class:`~blockparty.ratelimit.registry.RateLimitRegistry`, resolving which
providers are eligible for a given chain and managing rate limit budgets.
:class:`BlockpartyPoolBase` provides shared init, URL building, and client
caching for async and sync pool subclasses.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from pydantic import BaseModel

from blockparty._types import EXPLORER_PRIORITY, ExplorerType
from blockparty.backends import BlockscoutBackend, EtherscanBackend, ExplorerBackend, RoutescanBackend
from blockparty.exceptions import (
    ExplorerNotFoundError,
    InvalidAddressError,
    InvalidAPIKeyError,
    PremiumEndpointError,
)
from blockparty.models.registry import ExplorerInfo
from blockparty.ratelimit.budget import RateLimitBudget
from blockparty.ratelimit.registry import RateLimitRegistry
from blockparty.ratelimit.tiers import BlockscoutTier, TierSpec
from blockparty.registry.chain_registry import ChainRegistry
from blockparty.urls.builder import ExplorerURLs

if TYPE_CHECKING:
    from blockparty.client._base import BlockpartyClientBase
    from blockparty.client._middleware import RetryConfig

# ---------------------------------------------------------------------------
# Backend singletons (stateless — safe to share)
# ---------------------------------------------------------------------------

BACKENDS: dict[ExplorerType, ExplorerBackend] = {
    "etherscan": EtherscanBackend(),
    "routescan": RoutescanBackend(),
    "blockscout": BlockscoutBackend(),
}


# ---------------------------------------------------------------------------
# Credential model
# ---------------------------------------------------------------------------


class ProviderCredential(BaseModel):
    """Defines a provider and its authentication / rate limit configuration.

    The order of credentials in a :class:`ProviderSet` determines the
    fallback order — first credential is tried first.

    Attributes:
        type: The explorer provider.
        api_key: API key.  Required for Etherscan, and for Blockscout on
            chains Blockscout serves through its own API
            (:attr:`ExplorerInfo.requires_api_key`); a keyless Blockscout
            credential is skipped on those chains.  A Blockscout key is
            sent only to those chains, never to independently hosted
            Blockscout instances.  Optional for Routescan.
        tier: Rate limit tier for bucket configuration.  For Blockscout it
            also tells blockparty your plan, so the credential is skipped on
            chains that plan can't use (:attr:`ExplorerInfo.plans_allowed`).
            A Blockscout credential without a tier is taken to be on the
            Free plan; with a :class:`~blockparty.CustomRateLimit` (e.g. an
            Enterprise plan) the plan is unknown, and every chain is tried.
        chain_ids: If set, this credential is only used for these chain IDs.
            ``None`` (default) means the credential applies to all chains.
    """

    type: ExplorerType
    api_key: str | None = None
    tier: TierSpec = None
    chain_ids: frozenset[int] | None = None

    def matches_chain(self, chain_id: int) -> bool:
        """Check if this credential is eligible for the given chain."""
        return self.chain_ids is None or chain_id in self.chain_ids


# ---------------------------------------------------------------------------
# Resolved provider tuple
# ---------------------------------------------------------------------------


class ResolvedProvider:
    """A single eligible provider for a specific chain, ready to use.

    Bundles the credential, explorer info, backend, and rate limit budget.
    ``api_key`` is the key actually sent to this explorer, which is ``None``
    when the credential's key doesn't apply here (see
    :class:`ProviderCredential`).
    """

    __slots__ = ("credential", "explorer_info", "backend", "budget", "api_key")

    def __init__(
        self,
        credential: ProviderCredential,
        explorer_info: ExplorerInfo,
        backend: ExplorerBackend,
        budget: RateLimitBudget,
        api_key: str | None = None,
    ) -> None:
        self.credential = credential
        self.explorer_info = explorer_info
        self.backend = backend
        self.budget = budget
        self.api_key = api_key


def _api_key_for(cred: ProviderCredential, explorer: ExplorerInfo) -> str | None:
    """The key *cred* sends to *explorer*'s API.

    A Blockscout key belongs to Blockscout's own API, so it is sent only to
    chains served through it and never to independently hosted instances.
    """
    if cred.type == "blockscout" and not explorer.requires_api_key:
        return None
    return cred.api_key


def _blockscout_plan(cred: ProviderCredential) -> BlockscoutTier | None:
    """The Blockscout plan *cred* is on, or ``None`` if unknown.

    That's its ``tier`` if it is a :class:`~blockparty.BlockscoutTier`, and
    ``FREE`` if it has no tier.  Any other tier (a
    :class:`~blockparty.CustomRateLimit`, e.g. for an Enterprise plan) leaves
    the plan unknown.
    """
    if isinstance(cred.tier, BlockscoutTier):
        return cred.tier
    return BlockscoutTier.FREE if cred.tier is None else None


def _unusable_reason(cred: ProviderCredential, explorer: ExplorerInfo) -> str | None:
    """Why *cred* can't use *explorer*, or ``None`` if it can.

    An explorer that requires a key rejects keyless requests.  A chain
    restricted to some plans (``plans_allowed``) rejects any other plan (see
    :func:`_blockscout_plan`).  If the plan is unknown, the chain is tried,
    and a rejection is handled when the request fails.
    """
    if explorer.requires_api_key and _api_key_for(cred, explorer) is None:
        return f"the {cred.type} credential has no API key, which this chain requires"
    plans = explorer.plans_allowed
    plan = _blockscout_plan(cred)
    if plans and plan is not None and plan.value not in plans:
        names = [p.title() for p in plans]
        needed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"
        if cred.tier is None:
            return (
                f"the {cred.type} credential has no tier, so its plan is taken to be Free, "
                f"which doesn't cover this chain (needs {needed})"
            )
        return f"the {cred.type} credential's {plan.value.title()} plan doesn't cover this chain (needs {needed})"
    return None


def _usable_explorer(
    cred: ProviderCredential,
    chain_id: int,
    explorers_by_type: dict[ExplorerType, ExplorerInfo],
) -> ExplorerInfo | None:
    """The explorer *cred* would use on this chain, or ``None`` if it can't serve it."""
    explorer = explorers_by_type.get(cred.type)
    if explorer is None or not cred.matches_chain(chain_id) or _unusable_reason(cred, explorer) is not None:
        return None
    return explorer


# ---------------------------------------------------------------------------
# Provider set
# ---------------------------------------------------------------------------


class ProviderSet:
    """Ordered credential store with shared rate limiting.

    Holds an ordered list of :class:`ProviderCredential` and a
    :class:`~blockparty.ratelimit.registry.RateLimitRegistry`.  Multiple
    clients sharing one ``ProviderSet`` automatically share rate limit
    budgets for identical ``(provider, api_key)`` pairs.

    Example::

        providers = ProviderSet([
            ProviderCredential(type="etherscan", api_key="KEY", tier=EtherscanTier.STANDARD),
            ProviderCredential(type="routescan", tier=RoutescanTier.ANONYMOUS),
            ProviderCredential(type="blockscout", api_key="BLOCKSCOUT_KEY"),
        ])

        client_a = AsyncBlockpartyClient(chain_id=8453, providers=providers)
        client_b = AsyncBlockpartyClient(chain_id=42161, providers=providers)
        # Both share rate limit budgets via the same ProviderSet.
    """

    __slots__ = ("_credentials", "_rate_limit_registry")

    def __init__(
        self,
        credentials: list[ProviderCredential],
        *,
        rate_limit_registry: RateLimitRegistry | None = None,
    ) -> None:
        self._credentials = credentials
        # Explicit None check: a fresh registry is empty, so falsy via __len__.
        self._rate_limit_registry = rate_limit_registry if rate_limit_registry is not None else RateLimitRegistry()

    @property
    def rate_limit_registry(self) -> RateLimitRegistry:
        """The shared rate limit registry."""
        return self._rate_limit_registry

    def resolve_for_chain(
        self,
        chain_id: int,
        registry: ChainRegistry,
    ) -> list[ResolvedProvider]:
        """Return eligible providers for a chain, in priority order.

        Filters credentials by chain_id match and explorer availability,
        and skips keyless credentials for explorers that require a key.
        Each returned :class:`ResolvedProvider` includes the credential,
        explorer info, backend singleton, rate limit budget, and the key to
        send.

        A credential whose key doesn't apply to the explorer (a Blockscout
        key on an independently hosted instance) makes anonymous requests,
        so it shares the provider's anonymous rate limit budget, and its
        ``tier`` (which describes the key's plan) is not used.

        Args:
            chain_id: The EVM chain ID.
            registry: The chain registry for explorer lookup.

        Returns:
            An ordered list of resolved providers.

        Raises:
            ChainNotFoundError: If the chain is not in the registry.
        """
        entry = registry.get(chain_id)
        explorers_by_type: dict[ExplorerType, ExplorerInfo] = {e.type: e for e in entry.explorers}

        results: list[ResolvedProvider] = []
        for cred in self._credentials:
            explorer = _usable_explorer(cred, chain_id, explorers_by_type)
            if explorer is None:
                continue
            api_key = _api_key_for(cred, explorer)
            budget = self._rate_limit_registry.get_or_create(
                cred.type,
                api_key,
                cred.tier if api_key == cred.api_key else None,
            )
            results.append(
                ResolvedProvider(
                    credential=cred,
                    explorer_info=explorer,
                    backend=BACKENDS[cred.type],
                    budget=budget,
                    api_key=api_key,
                )
            )
        return results

    def supports_chain(self, chain_id: int, registry: ChainRegistry | None = None) -> bool:
        """Check if any provider in this set supports the given chain.

        Returns ``True`` if at least one credential matches the chain and the
        chain has a compatible explorer in the registry (one that accepts
        the credential: a keyless credential can't use an explorer that
        requires a key).  Does **not** create rate limit budgets or resolve
        full provider details — this is a lightweight check suitable for
        filtering.

        Args:
            chain_id: The EVM chain ID to check.
            registry: The chain registry for explorer lookup.
        """
        if registry is None:
            registry = ChainRegistry.load()
        if chain_id not in registry:
            return False
        explorers_by_type = {e.type: e for e in registry.get(chain_id).explorers}
        return any(_usable_explorer(cred, chain_id, explorers_by_type) is not None for cred in self._credentials)

    def _unusable_reasons(self, chain_id: int, registry: ChainRegistry) -> list[str]:
        """Why credentials for this chain's explorers can't use them (missing key, plan).

        Credentials for providers the chain doesn't have, or scoped to other
        chains, aren't reported.  Used to explain an empty resolution.
        """
        explorers_by_type = {e.type: e for e in registry.get(chain_id).explorers}
        reasons: list[str] = []
        for cred in self._credentials:
            explorer = explorers_by_type.get(cred.type)
            if explorer is None or not cred.matches_chain(chain_id):
                continue
            reason = _unusable_reason(cred, explorer)
            if reason is not None and reason not in reasons:
                reasons.append(reason)
        return reasons

    @classmethod
    def from_single(
        cls,
        explorer_type: ExplorerType | None,
        api_key: str | None,
        tier: TierSpec,
        chain_id: int,
        registry: ChainRegistry,
    ) -> ProviderSet:
        """Create a single-credential ProviderSet for backward compatibility.

        Used when a client is created with explicit ``explorer_type`` / ``api_key``
        instead of a ``ProviderSet``.

        Resolution logic:
            1. If ``explorer_type`` is given, use that.
            2. If ``api_key`` is provided (without type), prefer Etherscan.
            3. Otherwise, use priority order: Etherscan > Routescan > Blockscout.
               Without a key, explorers that require one are passed over
               (Etherscan, and Blockscout on chains served through its own
               API); if nothing else serves the chain,
               :class:`~blockparty.exceptions.ExplorerNotFoundError` says so.
        """
        if explorer_type is not None:
            return cls([ProviderCredential(type=explorer_type, api_key=api_key, tier=tier)])

        # Resolve from chain registry.
        explorers_by_type = {e.type: e for e in registry.get(chain_id).explorers}

        if api_key and "etherscan" in explorers_by_type:
            return cls([ProviderCredential(type="etherscan", api_key=api_key, tier=tier)])

        # Default priority order.
        needs_key: list[str] = []
        for ptype in EXPLORER_PRIORITY:
            explorer = explorers_by_type.get(ptype)
            if explorer is None:
                continue
            if not api_key and (ptype == "etherscan" or explorer.requires_api_key):
                needs_key.append(f"{ptype} requires an API key for this chain")
                continue
            return cls([ProviderCredential(type=ptype, api_key=api_key, tier=tier)])

        raise ExplorerNotFoundError(chain_id, reasons=needs_key)

    def __len__(self) -> int:
        return len(self._credentials)

    def __repr__(self) -> str:
        types = [c.type for c in self._credentials]
        return f"ProviderSet({types})"


# ---------------------------------------------------------------------------
# Fallback classification
# ---------------------------------------------------------------------------

# Errors that indicate a problem with the *input* — no provider can help.
_NON_FALLBACK_ERRORS: tuple[type[Exception], ...] = (
    InvalidAddressError,
    PremiumEndpointError,
)


def is_fallback_eligible(error: Exception) -> bool:
    """Determine whether an error should trigger a fallback to the next provider.

    Non-fallback errors (bad input, premium-only endpoints) are raised
    immediately.  Everything else — connection errors, rate limits, 5xx,
    auth failures — triggers a fallback with an appropriate warning.

    Returns:
        ``True`` if the pool should try the next provider.
    """
    return not isinstance(error, _NON_FALLBACK_ERRORS)


def is_auth_error(error: Exception) -> bool:
    """Check if an error is an authentication issue (for warning classification)."""
    return isinstance(error, InvalidAPIKeyError)


# ---------------------------------------------------------------------------
# Pool base class
# ---------------------------------------------------------------------------

ClientT = TypeVar("ClientT", bound="BlockpartyClientBase")


class BlockpartyPoolBase(Generic[ClientT]):
    """Shared base for async and sync connection pools.

    Handles provider/credential resolution, client caching, and URL building.
    Subclasses add lifecycle methods (``close``, context managers) and typed
    endpoint methods that delegate to the cached clients.

    All clients created by a pool share **one** HTTP transport, so
    connections (and TLS sessions) to a provider are reused across chains —
    Etherscan, for instance, serves every chain from a single host.

    Subclasses must set ``_client_class`` (the concrete client type) and
    ``_lazy_transport_class`` (the owned, lazily-created transport type).
    """

    _client_class: Callable[..., ClientT]  # set by subclasses
    _lazy_transport_class: type[Any]  # set by subclasses

    def __init__(
        self,
        credentials: list[ProviderCredential] | None = None,
        *,
        providers: ProviderSet | None = None,
        http_backend: str = "",
        transport: Any = None,
        cache_ttl: int = 30,
        retry: RetryConfig | None = None,
        registry: ChainRegistry | None = None,
    ) -> None:
        if providers is not None:
            self._providers = providers
        elif credentials is not None:
            self._providers = ProviderSet(credentials)
        else:
            raise ValueError("Either 'credentials' or 'providers' must be given.")

        self._http_backend = http_backend
        self._cache_ttl = cache_ttl
        self._retry = retry
        self._registry = registry if registry is not None else ChainRegistry.load()
        self._clients: dict[int, ClientT] = {}
        # A user-provided transport is shared as-is and never closed by us;
        # otherwise the pool owns one lazily-created transport for all chains.
        self._owns_transport = transport is None
        self._transport = self._lazy_transport_class(http_backend) if transport is None else transport

    def get_client(self, chain_id: int) -> ClientT:
        """Get or create a cached client for this chain."""
        client = self._clients.get(chain_id)
        if client is None:
            client = self._clients[chain_id] = self._client_class(
                chain_id=chain_id,
                providers=self._providers,
                http_backend=self._http_backend,
                transport=self._transport,
                cache_ttl=self._cache_ttl,
                retry=self._retry,
                registry=self._registry,
            )
        return client

    def urls(self, chain_id: int) -> ExplorerURLs:
        """Get a URL builder for the preferred explorer on this chain."""
        return self.get_client(chain_id).urls

    def urls_for(self, chain_id: int, explorer_type: ExplorerType | None) -> ExplorerURLs:
        """Get a URL builder for the explorer that actually served a response.

        Usage::

            resp = pool.get_internal_transactions(chain_id=8453, address="0x...")
            urls = pool.urls_for(8453, resp.provider)
            print(urls.tx(resp.result[0].hash))
        """
        return self.get_client(chain_id).urls_for(explorer_type)
