Changelog
=========

0.9.1
-----

**Fixed**

- The API reference on Read the Docs was empty: the docs build didn't
  install blockparty's dependencies, so nothing could be imported. It now
  installs the package itself.
- The docs showed version 0.1.0; they now show the installed package's
  version.

**Internal**

- CI builds the docs the way Read the Docs does, with warnings as errors.
- CI runs the project's locked ruff instead of the latest release.

0.9.0
-----

**Added**

- Retry with exponential backoff and jitter, on by default with
  ``RetryConfig(max_retries=2)``. When *every* provider fails with a transient
  error (timeout, connection failure, HTTP 429/5xx, API rate limit), the client
  waits and retries all providers in order. By default the backoff adds at
  most about 3 seconds of sleeping, plus the retried requests themselves. Pass ``retry=RetryConfig(...)`` to clients or pools to tune it, or
  ``retry=None`` to disable it. Each retry emits a ``RetryWarning`` (a
  ``FallbackWarning`` subclass).
- Pools accept ``transport=`` to share a session you provide.

**Fixed**

- Routescan's vanity-URL API moved to ``https://cdn.routescan.io/api/vanity-urls``;
  registry generation now uses the new URL. The bundled chain registry was
  regenerated (604 chains).
- Passing a ``requests.Session``, ``httpx.Client`` or ``aiohttp.ClientSession``
  as ``transport=`` failed on every request (raising ``PoolExhaustedError``):
  these sessions were mistaken for ready-made transports and never wrapped.
  All four supported session types now work.
- ``get_internal_transactions_by_hash()`` failed validation on Etherscan and
  Routescan, which omit ``hash`` from the result rows; ``hash`` is now filled
  from the requested ``txhash``.
- Internal transaction requests failed validation when a row had a blank
  ``gasUsed``, which Etherscan returns for a call whose parent reverted.
  ``InternalTransaction.gas_used`` is now ``int | None``, and is ``None``
  when the provider doesn't report it.
- Non-JSON bodies (e.g. a CDN error page served with ``200``), non-object
  JSON, and aiohttp total timeouts now raise ``TransportError`` subclasses and
  trigger provider fallback, consistently across aiohttp, httpx and requests.
  aiohttp connection resets now count as connection errors.
- ``ProviderSet.supports_chain()``, clients, and pools now honor an explicitly
  passed empty ``ChainRegistry`` instead of silently loading the bundled one.
- ``FallbackWarning`` now points at the caller's code (on Python 3.12+, even
  when the request went through a pool).
- A ``RateLimitRegistry`` passed to ``ProviderSet(rate_limit_registry=...)``
  was ignored while empty (which a new one always is), so ``ProviderSet``
  objects given the same registry did not share rate limit budgets.
- The response cache was shared between a client's providers, so two
  providers sending identical parameters (e.g. both without a key) shared
  cache entries. One provider's response could then be returned as
  another's, with the wrong ``response.provider``, or fail validation without
  falling back. Cache entries are now per provider.
- A client created without an API key or ``ProviderSet``
  (``AsyncBlockpartyClient(chain_id=...)``) picked Etherscan when available,
  which always fails without a key. It now picks the highest-priority
  explorer that works without one, and raises ``ExplorerNotFoundError``
  naming the providers that need a key if there is none.
- The docs said Blockscout's ``X-Ratelimit-*`` headers adjust rate limits on
  every response; nothing used them. The docs now say so, and the README no
  longer lists it as a feature.

**Changed**

- Chains that Blockscout hosts itself (108, including Ethereum, OP Mainnet,
  Gnosis and Polygon) now use Blockscout's API at
  ``https://api.blockscout.com/{chain_id}/api``, which requires an API key.
  Their per-chain hostnames sit behind bot protection or tight anonymous
  limits. The bundled registry marks these chains with the new
  ``ExplorerInfo.requires_api_key`` field, and ``SUPPORTED_CHAINS.md`` marks
  them **key**. Independently hosted Blockscout explorers are unchanged and
  need no key.
- On those chains, a Blockscout credential without a key is skipped, and
  ``ProviderSet.supports_chain()`` no longer counts it.
- Chains that need a paid Blockscout plan (Base, Base Sepolia, Polygon, ZKsync
  Era, ZKsync Era Sepolia) are recorded in the new
  ``ExplorerInfo.plans_allowed`` field and marked **paid** in
  ``SUPPORTED_CHAINS.md``. A Blockscout credential on a plan the chain
  doesn't allow is skipped there, like a keyless one. The plan comes from the
  credential's ``tier``: **a Blockscout credential without a tier is taken to
  be on the Free plan**, so on a paid plan, set e.g.
  ``tier=BlockscoutTier.BUILDER``. With a ``CustomRateLimit`` the plan is
  unknown and every chain is tried.
- When a client has no usable provider for a chain, ``ExplorerNotFoundError``
  says why each configured credential was skipped (missing key, or a plan
  that doesn't cover the chain), via the new ``reasons`` attribute.
- ``ChainNotSupportedError`` (a plan that doesn't cover the chain) now also
  covers Blockscout's HTTP 402 for paid-plan chains. A client remembers this
  error and skips that provider for its remaining calls, with no further
  requests or warnings. This also applies to Etherscan's free tier.
- Other HTTP errors from Blockscout's API are typed too: a bad key (401) or a
  missing one (402) raises ``InvalidAPIKeyError``, with an
  ``AuthFallbackWarning`` when falling back, and HTTP 429 raises
  ``RateLimitError``.
- A Blockscout key is sent only to ``api.blockscout.com``, never to an
  independently hosted Blockscout explorer. Requests to those explorers carry
  no key, so they use the anonymous Blockscout rate limit budget, and the
  credential's ``tier`` doesn't apply to them.
- ``BlockscoutTier`` now matches Blockscout's API plans: ``FREE`` (5 RPS),
  ``BUILDER`` (15), ``PRO`` (30) and ``BUSINESS`` (50). Their ``rpd`` values
  estimate each plan's credit allowance at 20 credits per call. The old
  ``ANONYMOUS`` and ``KEYED`` members were removed. For independently hosted
  Blockscout instances, leave ``tier`` unset: the 5 RPS default equals the
  old ``ANONYMOUS`` limit.
- Sessions that blockparty creates now use a 30 second total timeout
  (previously: none for requests, 5 seconds for httpx, 5 minutes for aiohttp).
  Sessions you pass in keep their own configuration.
- Pools share one HTTP session across all chains, so connections to a provider
  are reused.
- The rate limiter reserves tokens in arrival order instead of waking every
  waiter to retry, and one budget can safely be shared by sync and async clients.
- The response cache is bounded (256 entries per client), and expired entries
  are evicted.
- An unknown ``http_backend`` or unsupported ``transport`` type raises when the
  client is constructed rather than on its first request.
- Scalar endpoints that return ``null`` now yield ``""`` instead of ``"None"``.

**Internal**

- The sync client and pool are generated from their async sources by
  ``tools/unasync.py``; a test fails if they drift.
- The shared request/caching/fallback logic moved into ``BlockpartyClientBase``.
- ``mypy --strict`` passes and runs in CI.
- Registry regeneration is documented as ``uv run -m blockparty.registry.generate``,
  including how to check a run before committing it.
- Registry generation reads the chains on Blockscout's API from
  ``blockscout/backend-configs`` (``pro-api/prod/chains-config.json``) and
  skips all Blockscout chains if that list can't be fetched. It reads the
  paid-plan chains from ``api.blockscout.com/api/json/featured-chains``.
- Backends gained ``classify_http_error()`` to turn provider-specific HTTP
  error responses into typed exceptions, and ``TransportHTTPError`` keeps
  the start of the response body as ``body``.

0.8.0
-----

- ``AsyncBlockpartyPool.get_client()`` / ``SyncBlockpartyPool.get_client()`` are
  now public (formerly ``_get_client``) and typed to return the pool's client class.
- The API reference lists every explorer endpoint method, grouped by category.

0.7.5
-----

- Bundled chain registry regenerated (708 chains).

0.7.1
-----

- Add ``ProviderSet.supports_chain()`` to assist comprehension-based constructors

0.7.0
-----

- Workflow fixes
- Refactoring in common classes

0.6.0
-----

Initial release.

- Async and sync clients for Etherscan, Routescan, and Blockscout
- Normalized Pydantic response models with hex coercion
- ``ProviderSet`` with ordered credentials, per-chain key scoping, shared rate limits
- Automatic provider fallback with ``FallbackWarning``
- ``response.provider`` indicates which explorer served each response
- Frontend URL builder with ``.urls`` and ``.urls_for(resp.provider)``
- Pluggable HTTP transport (aiohttp, requests, httpx)
- Transport injection for custom sessions
- Response cache with per-request ``force_refresh``
- Bundled chain registry (600+ chains) with offline lookup
- ``py.typed`` PEP 561 marker
- Python 3.10–3.14 support
