"""Shared client logic for :class:`AsyncBlockpartyClient` and :class:`SyncBlockpartyClient`.

Everything except the two I/O suspension points (rate-limit wait and HTTP
request) lives here: provider resolution, request building, cache lookup,
response parsing, fallback bookkeeping, and URL builders.  The async and sync
``_execute`` loops are thin shells over these helpers.
"""

from __future__ import annotations

import os
import sys
import warnings
from collections.abc import Hashable, Mapping
from typing import Any, NoReturn

from blockparty._types import ExplorerType
from blockparty.client._endpoints import ENDPOINT_REGISTRY, Endpoint, build_call_kwargs, parse_endpoint_response
from blockparty.client._middleware import ResponseCache, RetryConfig
from blockparty.client._transport import TransportHTTPError
from blockparty.exceptions import ChainNotSupportedError, ExplorerNotFoundError, PoolExhaustedError
from blockparty.models.registry import ExplorerInfo
from blockparty.pool._base import (
    ProviderSet,
    ResolvedProvider,
    is_auth_error,
    is_fallback_eligible,
)
from blockparty.ratelimit.tiers import TierSpec
from blockparty.registry.chain_registry import ChainRegistry
from blockparty.urls.builder import ExplorerURLs
from blockparty.warnings import AuthFallbackWarning, FallbackWarning, RetryWarning

# ---------------------------------------------------------------------------
# Base client class
# ---------------------------------------------------------------------------


class BlockpartyClientBase:
    """Shared base for async and sync clients.

    Handles provider resolution, caching, request building, response
    parsing, fallback bookkeeping, and URL building.  Subclasses add the
    transport, the ``_execute()`` I/O loop, lifecycle methods, and the
    typed endpoint methods.
    """

    def __init__(
        self,
        chain_id: int,
        *,
        providers: ProviderSet | None = None,
        explorer_type: ExplorerType | None = None,
        api_key: str | None = None,
        tier: TierSpec = None,
        cache_ttl: int = 30,
        retry: RetryConfig | None = None,
        registry: ChainRegistry | None = None,
    ) -> None:
        self._chain_id = chain_id
        self._retry = retry
        self._registry = registry if registry is not None else ChainRegistry.load()
        self._cache = ResponseCache(ttl=cache_ttl)

        # Build or use the provided ProviderSet.  (Explicit None check: an
        # empty ProviderSet is falsy via __len__ but must still be honored.)
        if providers is None:
            providers = ProviderSet.from_single(explorer_type, api_key, tier, chain_id, self._registry)
        self._providers = providers

        # Resolve providers for this chain (ordered, filtered).
        self._resolved: list[ResolvedProvider] = self._providers.resolve_for_chain(chain_id, self._registry)
        if not self._resolved:
            raise ExplorerNotFoundError(chain_id, reasons=self._providers._unusable_reasons(chain_id, self._registry))

        # Providers whose plan doesn't cover this chain, learned from a failed
        # request.  A plan doesn't change mid-run, so they're skipped from then on.
        self._unavailable: dict[ResolvedProvider, ChainNotSupportedError] = {}

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def chain_id(self) -> int:
        """The EVM chain ID this client is configured for."""
        return self._chain_id

    @property
    def explorer_type(self) -> ExplorerType:
        """The primary (first) explorer type for this client."""
        return self._resolved[0].explorer_info.type

    @property
    def urls(self) -> ExplorerURLs:
        """Get a URL builder for this client's primary (preferred) explorer."""
        return self._urls_from(self._resolved[0].explorer_info)

    def urls_for(self, explorer_type: ExplorerType | None) -> ExplorerURLs:
        """Get a URL builder for a specific explorer type.

        Useful after a fallback — pass ``response.provider`` to get URLs
        matching the explorer that actually served the response::

            resp = client.get_internal_transactions(address="0x...")
            urls = client.urls_for(resp.provider)
            print(urls.tx(resp.result[0].hash))

        Falls back to the primary explorer if *explorer_type* is ``None``
        or not found among the resolved providers.
        """
        for rp in self._resolved:
            if rp.credential.type == explorer_type:
                return self._urls_from(rp.explorer_info)
        return self.urls

    def _urls_from(self, info: ExplorerInfo) -> ExplorerURLs:
        return ExplorerURLs(
            explorer_type=info.type,
            frontend_url=info.frontend_url,
            frontend_url_vanity=info.frontend_url_vanity,
            chain_id=self._chain_id,
            is_testnet=self._registry.get(self._chain_id).is_testnet,
        )

    # ------------------------------------------------------------------
    # _execute() building blocks (I/O-free)
    # ------------------------------------------------------------------

    @staticmethod
    def _prepare(ep_name: str, kwargs: Mapping[str, Any]) -> tuple[Endpoint, dict[str, Any]]:
        """Look up the endpoint and map Python kwargs to API params (once per call)."""
        ep = ENDPOINT_REGISTRY[ep_name]
        return ep, build_call_kwargs(ep, kwargs)

    @staticmethod
    def _request_params(rp: ResolvedProvider, api_params: dict[str, Any]) -> dict[str, str]:
        """Finalize the query string for one provider (adds its API key, if it sends one)."""
        return rp.backend.build_request_params(api_key=rp.api_key, **api_params)

    @staticmethod
    def _cache_key(rp: ResolvedProvider, params: dict[str, str]) -> Hashable:
        """Cache key for one provider's request.

        Scoped to the provider: two providers can send identical params (both
        keyless, say), and one's raw payload must never be parsed as the
        other's.
        """
        return (rp.credential.type, rp.explorer_info.api_url, ResponseCache.make_key(params))

    def _from_cache(self, ep: Endpoint, rp: ResolvedProvider, params: dict[str, str]) -> Any | None:
        """Return a parsed cached response for this provider's request, if any."""
        cached = self._cache.get(self._cache_key(rp, params))
        return None if cached is None else self._parse(ep, rp, params, cached)

    def _accept(self, ep: Endpoint, rp: ResolvedProvider, params: dict[str, str], data: dict[str, Any]) -> Any:
        """Parse a fresh response and cache the raw payload only if it parsed."""
        result = self._parse(ep, rp, params, data)
        self._cache.set(self._cache_key(rp, params), data)
        return result

    @staticmethod
    def _parse(ep: Endpoint, rp: ResolvedProvider, params: dict[str, str], data: dict[str, Any]) -> Any:
        result = parse_endpoint_response(ep, data, rp.backend, params)
        result.provider = rp.credential.type
        return result

    def _record_failure(
        self,
        errors: list[tuple[ExplorerType, Exception]],
        rp: ResolvedProvider,
        exc: Exception,
    ) -> None:
        """Re-raise errors no provider can fix; otherwise record + warn and move on.

        HTTP errors are first classified by the provider's backend.  A
        :class:`ChainNotSupportedError` also marks the provider unavailable
        for this client (see :meth:`_skip_unavailable`).
        """
        if isinstance(exc, TransportHTTPError):
            exc = rp.backend.classify_http_error(exc)
        if not is_fallback_eligible(exc):
            raise exc
        if isinstance(exc, ChainNotSupportedError):
            self._unavailable[rp] = exc
        errors.append((rp.credential.type, exc))
        _warn(
            f"{rp.credential.type} failed for chain {self._chain_id}: {exc}",
            AuthFallbackWarning if is_auth_error(exc) else FallbackWarning,
        )

    def _skip_unavailable(self, errors: list[tuple[ExplorerType, Exception]], rp: ResolvedProvider) -> bool:
        """Whether to skip *rp* because its plan is known not to cover this chain.

        A skipped provider's error is recorded again (it still counts toward
        retry decisions and ``PoolExhaustedError``), but without a request or
        another warning.
        """
        exc = self._unavailable.get(rp)
        if exc is None:
            return False
        errors.append((rp.credential.type, exc))
        return True

    def _retry_delay(self, round_errors: list[tuple[ExplorerType, Exception]], retries_done: int) -> float | None:
        """Backoff before another round, or ``None`` to give up.

        Retries only when retrying is enabled, budget remains, and *every*
        provider in the round just finished failed with a transient error.
        """
        retry = self._retry
        if retry is None or retries_done >= retry.max_retries or not round_errors:
            return None
        if not all(retry.should_retry(exc) for _, exc in round_errors):
            return None
        delay = retry.delay(retries_done)
        _warn(
            f"All providers failed transiently for chain {self._chain_id}; "
            f"retrying in {delay:.1f}s (retry {retries_done + 1} of {retry.max_retries})",
            RetryWarning,
        )
        return delay

    def _exhausted(self, errors: list[tuple[ExplorerType, Exception]]) -> NoReturn:
        if errors:
            raise PoolExhaustedError(errors)
        raise ExplorerNotFoundError(self._chain_id)


# ---------------------------------------------------------------------------
# Warning helper
# ---------------------------------------------------------------------------

_PACKAGE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + os.sep


def _warn(message: str, category: type[Warning]) -> None:
    """Emit a warning attributed to the first caller frame outside blockparty.

    That way it points at user code whether the call came via a client or a
    pool.  Before Python 3.12 (no ``skip_file_prefixes``), a fixed stack depth
    is used, which assumes the caller is a client method invoked directly by
    ``_execute()``.
    """
    if sys.version_info >= (3, 12):
        warnings.warn(message, category, skip_file_prefixes=(_PACKAGE_DIR,))
    else:  # _warn -> helper method -> _execute -> endpoint method -> caller
        warnings.warn(message, category, stacklevel=5)
