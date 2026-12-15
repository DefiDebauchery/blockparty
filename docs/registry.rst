Chain Registry
==============

blockparty bundles a snapshot of 600+ EVM chains with their explorer
configurations. The registry is loaded from a JSON file and provides
lookup, listing, and search.

.. code-block:: python

   from blockparty import ChainRegistry

   registry = ChainRegistry.load()

   entry = registry.get(8453)
   print(entry.name)        # "Base Mainnet"
   print(entry.is_testnet)  # False
   for explorer in entry.explorers:
       print(f"  {explorer.type}: {explorer.frontend_url}")

   matches = registry.search("base")

Custom registry file
--------------------

.. code-block:: python

   registry = ChainRegistry.load(path="/etc/myapp/chains.json")

Regenerating
------------

The bundled ``chains.json`` is a checked-in snapshot. Maintainers refresh it
from the live Etherscan, Routescan, and Blockscout chain-list APIs using
`uv <https://docs.astral.sh/uv/>`_, from a clone of the repository:

.. code-block:: bash

   uv sync                                  # first time only
   uv run -m blockparty.registry.generate

``uv run`` executes inside the project environment, where blockparty is
installed from the checkout in editable mode, so there is nothing to install
or activate first (``uv run`` also syncs the environment if it is stale). In
an already-activated virtualenv, ``python -m blockparty.registry.generate`` is
equivalent.

The generator:

1. fetches the Etherscan, Routescan (mainnet and testnet), and Blockscout
   chain lists, the list of chains Blockscout serves through its own API and
   which of them need a paid plan, and Routescan's vanity hostnames,
   concurrently;
2. points the explorers Blockscout hosts for those chains at
   ``https://api.blockscout.com/{chain_id}/api``, marks them
   ``requires_api_key``, and records the plans allowed on paid-plan chains;
3. merges the chain lists by chain ID;
4. applies the Routescan vanity hostnames;
5. writes ``src/blockparty/registry/data/chains.json`` and
   ``SUPPORTED_CHAINS.md`` at the project root.

Chains where Routescan's ``publicApi`` flag is ``false`` are excluded
(they appear in Routescan's chain list but don't actually have API access).

Blockscout's API chain list comes from
`blockscout/backend-configs <https://github.com/blockscout/backend-configs/blob/main/pro-api/prod/chains-config.json>`_,
the same file Blockscout's docs use. If it can't be fetched, all Blockscout
chains are skipped (reported with ``✗``), since their API URLs would be
wrong. A listed chain with no Blockscout-hosted explorer in Blockscout's chain
list is reported with ``⚠`` and left as is.

The paid-plan chains come from ``https://api.blockscout.com/api/json/featured-chains``.
If that can't be fetched (``✗``), the chains are written without plan data.
That's safe but worth fixing before committing: clients then only learn a
chain's plan restriction from a failed request (see :ref:`blockscout-api-keys`).

**Review the output before committing.** Each source prints ``✓`` with a
count or ``✗`` with an error. A failed source is skipped rather than aborting
the run, so a ``✗`` means that provider's chains are *missing* from the files
just written. Don't commit a partial run. Check the size of the change and
run the tests:

.. code-block:: bash

   git diff --stat -- src/blockparty/registry/data/chains.json SUPPORTED_CHAINS.md
   uv run pytest

.. note::

   The generator writes into the source tree, so it is meant to be run from a
   checkout. Run against a regular (non-editable) install, it would overwrite
   the installed package's data instead. This is also why it is a ``-m``
   module rather than an installed console script. To use different chain
   data in your own application, build a JSON file and load it with
   ``ChainRegistry.load(path=...)`` (see above).

Registry data model
-------------------

Each chain entry contains:

- ``chain_id`` — The EVM chain ID
- ``name`` — Human-readable chain name
- ``is_testnet`` — Whether it's a testnet
- ``explorers`` — List of ``ExplorerInfo`` objects, each with:

  - ``type`` — ``"etherscan"``, ``"routescan"``, or ``"blockscout"``
  - ``api_url`` — Full base URL for API calls
  - ``frontend_url`` — Human-facing explorer URL
  - ``frontend_url_vanity`` — Vanity hostname (Routescan only)
  - ``status`` — Etherscan chain status code (0/1/2)
  - ``hosted_by`` — Blockscout hosting indicator
  - ``requires_api_key`` — Blockscout only: ``true`` for chains served
    through Blockscout's own API (``api.blockscout.com``), which needs a key;
    ``false`` for independently hosted instances (see
    :ref:`blockscout-api-keys`)
  - ``plans_allowed`` — Blockscout only: for chains restricted to paid
    plans, the plans that may use them as ``BlockscoutTier`` values (e.g.
    ``["builder", "business", "pro"]``); ``null`` when any plan may
