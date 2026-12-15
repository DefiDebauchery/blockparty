Connection Pool
===============

``AsyncBlockpartyPool`` and ``SyncBlockpartyPool`` are convenience wrappers
that create and cache clients per chain. They use a ``ProviderSet`` under the
hood, so all fallback and rate limiting works automatically.

.. code-block:: python

   from blockparty import AsyncBlockpartyPool, ProviderCredential, EtherscanTier

   async with AsyncBlockpartyPool(
       credentials=[
           ProviderCredential(type="etherscan", api_key="KEY", tier=EtherscanTier.STANDARD),
           ProviderCredential(type="routescan"),
           ProviderCredential(type="blockscout", api_key="BLOCKSCOUT_KEY"),
       ],
   ) as pool:
       base_txs = await pool.get_internal_transactions(chain_id=8453, address="0x...", limit=10)
       arb_txs = await pool.get_internal_transactions(chain_id=42161, address="0x...", limit=10)

       # URL for preferred explorer
       print(pool.urls(8453).tx("0xabc123..."))

       # URL for the explorer that actually answered
       print(pool.urls_for(8453, base_txs.provider).tx("0xabc123..."))

You can also pass an existing ``ProviderSet``:

.. code-block:: python

   pool = AsyncBlockpartyPool(providers=my_provider_set)

Shared HTTP session
-------------------

Every client a pool creates shares **one** HTTP session, so connections (and
TLS handshakes) to a provider are reused across chains — Etherscan, for
example, serves every chain from the same host. The session is opened on the
first request and closed by ``pool.close()`` / the context manager.

To supply your own session instead (proxies, custom timeouts), pass
``transport=``. The pool shares it across all chains and never closes it:

.. code-block:: python

   import aiohttp

   async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
       async with AsyncBlockpartyPool(credentials=[...], transport=session) as pool:
           ...

Sync pool
---------

.. code-block:: python

   from blockparty import SyncBlockpartyPool, ProviderCredential

   with SyncBlockpartyPool(
       credentials=[
           ProviderCredential(type="routescan"),
           ProviderCredential(type="blockscout", api_key="BLOCKSCOUT_KEY"),
       ],
   ) as pool:
       resp = pool.get_internal_transactions(chain_id=8453, address="0x...", limit=10)
