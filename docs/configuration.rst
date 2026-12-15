Client Configuration
====================

Explicit explorer and API key
-----------------------------

.. code-block:: python

   from blockparty import AsyncBlockpartyClient, EtherscanTier

   async with AsyncBlockpartyClient(
       chain_id=8453,
       explorer_type="etherscan",
       api_key="YOUR_ETHERSCAN_KEY",
       tier=EtherscanTier.STANDARD,
   ) as client:
       response = await client.get_internal_transactions(address="0x...")

Without an API key
------------------

No key required: the client picks the highest-priority explorer that works
without one (priority: Etherscan > Routescan > Blockscout). Etherscan always
needs a key, so on Ethereum this is Routescan:

.. code-block:: python

   async with AsyncBlockpartyClient(chain_id=1) as client:
       response = await client.get_internal_transactions(address="0x...")

Chains that Blockscout serves through its own API need a Blockscout key (see
:ref:`blockscout-api-keys`). If no explorer for the chain works without a key
(Base, for example, has only Etherscan and Blockscout's API), the client raises
``ExplorerNotFoundError`` naming the providers that need one.

Tuning cache
------------

.. code-block:: python

   client = AsyncBlockpartyClient(
       chain_id=1,
       cache_ttl=60,       # Cache responses for 60 seconds (default: 30, 0 disables)
   )

Force-refresh a cached response
--------------------------------

.. code-block:: python

   response = await client.get_internal_transactions(
       address="0x...",
       force_refresh=True,
   )

Using httpx instead of aiohttp
------------------------------

.. code-block:: python

   async with AsyncBlockpartyClient(chain_id=1, http_backend="httpx") as client:
       response = await client.get_internal_transactions(address="0x...")

Passing a pre-configured transport
-----------------------------------

.. code-block:: python

   import httpx

   # You control the session lifecycle
   my_http = httpx.AsyncClient(timeout=60, proxy="http://proxy:8080")
   async with AsyncBlockpartyClient(chain_id=1, transport=my_http) as client:
       response = await client.get_internal_transactions(address="0x...")
   # blockparty does NOT close my_http — you do
   await my_http.aclose()

Supported session types are ``aiohttp.ClientSession`` and ``httpx.AsyncClient``
(async) and ``requests.Session`` and ``httpx.Client`` (sync). Any other object
conforming to the ``AsyncTransport`` / ``SyncTransport`` protocol (``request()``
returning parsed JSON, and ``close()``) is accepted as-is, including mocks for
testing.

Sessions that blockparty creates itself use a 30 second total timeout
(``blockparty.client._transport.DEFAULT_TIMEOUT``). Sessions you pass in keep
their own timeout configuration; to change the timeout, pass a session.
