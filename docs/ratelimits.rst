Rate Limits & Tiers
===================

blockparty enforces per-``(provider, api_key)`` rate limiting using a token
bucket algorithm. Rate limit budgets are shared across all clients that use
the same credential (via ``ProviderSet`` or the same ``RateLimitRegistry``).

Provider tiers
--------------

Each provider has built-in tier enums encoding their known plan limits:

.. list-table::
   :header-rows: 1
   :widths: 20 25 10 15

   * - Provider
     - Tier
     - RPS
     - RPD
   * - Etherscan
     - ``FREE``
     - 3
     - 100,000
   * - Etherscan
     - ``LITE``
     - 5
     - 100,000
   * - Etherscan
     - ``STANDARD``
     - 10
     - 200,000
   * - Etherscan
     - ``ADVANCED``
     - 20
     - 500,000
   * - Etherscan
     - ``PROFESSIONAL``
     - 30
     - 1,000,000
   * - Routescan
     - ``ANONYMOUS`` (no key)
     - 2
     - 10,000
   * - Routescan
     - ``FREE``
     - 5
     - 100,000
   * - Routescan
     - ``STANDARD``
     - 10
     - 200,000
   * - Routescan
     - ``ADVANCED``
     - 20
     - 500,000
   * - Routescan
     - ``PROFESSIONAL``
     - 30
     - 1,000,000
   * - Routescan
     - ``PRO_PLUS``
     - 30
     - 1,500,000
   * - Blockscout
     - ``FREE``
     - 5
     - ~5,000
   * - Blockscout
     - ``BUILDER``
     - 15
     - ~166,666
   * - Blockscout
     - ``PRO``
     - 30
     - ~833,333
   * - Blockscout
     - ``BUSINESS``
     - 50
     - ~5,000,000

Blockscout plans meter *credits* rather than requests. Most calls cost 20
credits, and only the Free allowance (100K credits) resets daily; paid
allowances are monthly (100M, 500M and 3B credits). The RPD values above are
estimates: credits at 20 per call, with monthly allowances spread over 30 days.
Every plan, including Free, requires an API key. For Enterprise plans, use
``CustomRateLimit``. Independently hosted Blockscout explorers set their own limits;
leave ``tier`` unset (5 RPS) or use ``CustomRateLimit``.

A ``BlockscoutTier`` also tells blockparty your plan, so the credential is
skipped on chains that need a higher one. Without a tier, a Blockscout
credential is taken to be on the Free plan, so set it if you pay for one (see
:ref:`blockscout-api-keys`).

Custom rate limits
------------------

For enterprise plans or non-standard limits:

.. code-block:: python

   from blockparty import AsyncBlockpartyClient, CustomRateLimit

   client = AsyncBlockpartyClient(
       chain_id=8453,
       explorer_type="etherscan",
       api_key="ENTERPRISE_KEY",
       tier=CustomRateLimit(rps=50, rpd=2_000_000),
   )

Rate limit headers
------------------

Blockscout sends rate limit headers (``X-Ratelimit-Limit``,
``X-Ratelimit-Remaining``, ``X-Ratelimit-Reset``, and ``X-Credits-Remaining``
on its API), but blockparty doesn't use them yet: each budget's rate comes
only from its tier. ``RateLimitBudget.update_from_headers()`` exists for a
future version, once the headers' meaning on ``api.blockscout.com`` is
confirmed. Neither daily request limits nor Blockscout credits are enforced,
so keep an eye on your usage on the Free plan (100K credits, about 5,000
calls, a day).
