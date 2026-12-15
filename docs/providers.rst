Shared Providers
================

``ProviderSet`` is the key to sharing rate limits and credentials across
multiple clients. When multiple clients share a ``ProviderSet``, identical
``(provider, api_key)`` pairs automatically share one rate limit budget.

Multi-chain with shared rate limits
------------------------------------

.. code-block:: python

   import asyncio
   from blockparty import (
       AsyncBlockpartyClient,
       ProviderSet,
       ProviderCredential,
       EtherscanTier,
       RoutescanTier,
   )

   providers = ProviderSet([
       ProviderCredential(
           type="etherscan",
           api_key="YOUR_KEY",
           tier=EtherscanTier.STANDARD,
       ),
       ProviderCredential(type="routescan", tier=RoutescanTier.ANONYMOUS),
       ProviderCredential(type="blockscout", api_key="YOUR_BLOCKSCOUT_KEY"),
   ])

   # All clients share one rate limit budget for ("etherscan", "YOUR_KEY")
   clients = {
       "base": AsyncBlockpartyClient(chain_id=8453, providers=providers),
       "arbitrum": AsyncBlockpartyClient(chain_id=42161, providers=providers),
       "optimism": AsyncBlockpartyClient(chain_id=10, providers=providers),
   }

   results = await asyncio.gather(*[
       c.get_internal_transactions(address="0x...")
       for c in clients.values()
   ])

   for c in clients.values():
       await c.close()

Per-chain API keys
------------------

.. code-block:: python

   providers = ProviderSet([
       # Premium key for Base and Optimism only
       ProviderCredential(
           type="etherscan",
           api_key="PREMIUM_KEY",
           tier=EtherscanTier.STANDARD,
           chain_ids=frozenset({8453, 10}),
       ),
       # Free key for everything else
       ProviderCredential(
           type="etherscan",
           api_key="FREE_KEY",
           tier=EtherscanTier.FREE,
       ),
       # Fallbacks
       ProviderCredential(type="routescan"),
       ProviderCredential(type="blockscout", api_key="BLOCKSCOUT_KEY"),
   ])

When a client for chain 8453 runs, it tries ``PREMIUM_KEY`` first (matches via
``chain_ids``), then ``FREE_KEY`` (matches all chains), then Routescan, then
Blockscout. A client for chain 42161 skips ``PREMIUM_KEY`` (not in its
``chain_ids``) and starts with ``FREE_KEY``.

.. _blockscout-api-keys:

Blockscout API keys
-------------------

Blockscout serves the chains it hosts itself (Ethereum, OP Mainnet, Gnosis,
Polygon and about a hundred more) through its own API at
``api.blockscout.com``, which requires an API key from the
`Blockscout developer portal <https://dev.blockscout.com>`_. The other
Blockscout explorers are run independently by the chains themselves and need
no key. The chain registry records which is which
(``ExplorerInfo.requires_api_key``), and ``SUPPORTED_CHAINS.md`` marks the
chains that need a key.

blockparty handles the difference for you:

- A Blockscout key is sent only to ``api.blockscout.com``, never to an
  independently hosted explorer.
- A Blockscout credential without a key is skipped on chains that need one,
  and the next provider is tried instead. ``ProviderSet.supports_chain()``
  doesn't count it for those chains. If no provider is left, the client
  raises ``ExplorerNotFoundError``, whose message says which credential
  lacks a key.
- Requests to independently hosted explorers carry no key, so they use the
  anonymous Blockscout rate limit budget rather than your key's, and the
  credential's ``tier`` doesn't apply to them.

.. code-block:: python

   from blockparty import BlockscoutTier, ProviderCredential

   ProviderCredential(type="blockscout", api_key="proapi_...", tier=BlockscoutTier.FREE)

Paid-plan chains
~~~~~~~~~~~~~~~~

Some chains need a paid Blockscout plan. At the time of writing these are
Base, Base Sepolia, Polygon, ZKsync Era and ZKsync Era Sepolia (Blockscout
lists them at ``https://api.blockscout.com/api/json/featured-chains``). The
chain registry records the plans each one allows
(``ExplorerInfo.plans_allowed``), and ``SUPPORTED_CHAINS.md`` marks them
**paid**.

blockparty reads your plan from the credential's ``tier``, and a Blockscout
credential without a tier is taken to be on the Free plan. On a chain the
plan doesn't cover, the credential is skipped, just like a keyless one: the
next provider serves the chain, and if none is left, ``ExplorerNotFoundError``
names the plans required. **On a paid plan, set the tier** (e.g.
``tier=BlockscoutTier.BUILDER``), or these chains are skipped.

.. code-block:: python

   ProviderCredential(type="blockscout", api_key="proapi_...", tier=BlockscoutTier.BUILDER)

With a ``CustomRateLimit`` (e.g. for an Enterprise plan), the plan is unknown,
so every chain is tried. The same happens on a chain Blockscout restricted
after your copy of the registry was generated. If Blockscout rejects the
request with HTTP 402, the error is raised as ``ChainNotSupportedError`` and
the next provider is tried, with a ``FallbackWarning``. The client then
remembers that this provider can't serve the chain and skips it on later
calls, without sending a request or warning again. Etherscan's free tier is
handled the same way: it rejects some chains (Base, OP Mainnet and others)
with "Free API access is not supported for this chain".

Provider fallback
-----------------

Every client with multiple providers in its ``ProviderSet`` automatically
falls back on transient errors (rate limits, 5xx, auth failures):

.. code-block:: python

   # If Etherscan rate-limits or is down, Routescan is tried next
   async with AsyncBlockpartyClient(chain_id=8453, providers=providers) as client:
       response = await client.get_internal_transactions(address="0x...")

Non-recoverable errors (invalid address, premium-only endpoint) raise immediately
without trying other providers.

Retries
-------

Fallback handles one provider failing. When *every* provider fails with a
transient error (timeouts, connection failures, HTTP 429/5xx, API rate-limit
responses), the client waits and tries all of them again, in order. This is
called a retry *round*:

1. Try each provider once, falling back immediately on failure (no waiting).
2. If all of them failed transiently, sleep with exponential backoff and jitter,
   then run another round.
3. Give up after ``max_retries`` extra rounds and raise ``PoolExhaustedError``,
   whose ``provider_errors`` lists every attempt.

A round that includes a permanent failure (bad API key, unsupported chain, an
unclassified API error) is not retried, because repeating it would fail the
same way. A single-provider client gets ordinary retry-with-backoff. Every
attempt, including retries, goes through the rate limiter.

Retries are on by default, with ``RetryConfig(max_retries=2)``. They only
happen when every provider is failing, and the backoff adds at most about
3 seconds of sleeping (1 s, then 2 s, ±25% jitter). Each extra round also
re-sends the requests themselves. If providers are *timing out*, a round can
take up to one request timeout (30 seconds by default) per provider, so
latency-sensitive callers may want fewer retries. To tune or disable them:

.. code-block:: python

   from blockparty import AsyncBlockpartyClient, RetryConfig

   # More patient: 4 retries, starting at 0.5 s, capped at 10 s per wait
   retry = RetryConfig(max_retries=4, backoff_base=0.5, max_backoff=10)
   client = AsyncBlockpartyClient(chain_id=8453, providers=providers, retry=retry)

   # No retries: fail as soon as each provider has been tried once
   client = AsyncBlockpartyClient(chain_id=8453, providers=providers, retry=None)

Pools accept the same ``retry=`` argument and pass it to every chain's client.
``Retry-After`` headers are not consulted yet.

Every response includes ``response.provider`` indicating which explorer
actually served the data. See :doc:`urls` for how to generate URLs matching
the actual provider.

Handling fallback warnings
--------------------------

.. code-block:: python

   import warnings
   import logging
   from blockparty import FallbackWarning

   # Route warnings to the logging system
   logging.captureWarnings(True)

   # Or escalate to exceptions
   warnings.filterwarnings("error", category=FallbackWarning)

   # Silence only the retry notices (RetryWarning subclasses FallbackWarning)
   from blockparty import RetryWarning
   warnings.filterwarnings("ignore", category=RetryWarning)
