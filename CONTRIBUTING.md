# Contributing to blockparty

## Development Setup

```bash
git clone https://github.com/DefiDebauchery/blockparty.git
cd blockparty
uv sync                   # installs the package + the `dev` dependency group
```

(`dev` is a [dependency group](https://packaging.python.org/en/latest/specifications/dependency-groups/),
not an extra; with plain pip use `pip install -e . --group dev`.)

## Running Tests

```bash
uv run pytest                    # full suite
uv run pytest tests/ -v          # verbose
uv run pytest tests/ -k "async"  # filter by name
```

All tests run without network access using mock transports.
The `live_test.py` script exercises real APIs — run it manually
to verify end-to-end behavior:

```bash
python live_test.py
ETHERSCAN_API_KEY=your_key python live_test.py
```

## Linting

```bash
uv run ruff check .       # lint
uv run ruff format .      # auto-format
uv run mypy src           # strict type check
```

CI runs all three on every push. Fix all issues before submitting a PR.

## Generated sync code

`client/sync_client.py` and `pool/sync_pool.py` are **generated** from their
async counterparts by `tools/unasync.py`. Never edit them directly. Change the
async module, then regenerate:

```bash
uv run tools/unasync.py
```

`tests/test_unasync.py` fails if a generated file is stale.

## Regenerating the chain registry

From the repository root:

```bash
uv run -m blockparty.registry.generate
```

This fetches the live Etherscan, Routescan, and Blockscout chain lists and
rewrites `src/blockparty/registry/data/chains.json` and `SUPPORTED_CHAINS.md`.
No install or venv activation is needed; `uv run` uses the project environment.

A provider that fails to respond is reported with `✗` and **skipped**, and the
files are still written without its chains. Check the output and the diff
before committing:

```bash
git diff --stat -- src/blockparty/registry/data/chains.json SUPPORTED_CHAINS.md
uv run pytest
```

Note the registry refresh in `docs/changelog.rst` (with the new chain count).
See the [registry docs](https://blockparty.readthedocs.io/en/latest/registry.html#regenerating)
for details.

## Adding a New Endpoint

Every API endpoint is defined once in `ENDPOINT_REGISTRY` and then exposed
as an explicit method on both client classes. Adding a new endpoint
requires touching three files (plus running the sync generator) — no changes to the transport, caching, rate
limiting, or fallback logic.

### Step 1: Define the response model (if needed)

If the endpoint returns a new data shape, add a Pydantic model in
`src/blockparty/models/responses.py`:

```python
class NewThing(_Record):  # _Record accepts both API aliases and field names
    some_field: CoercedInt = Field(alias="someField")
    other_field: str = Field(alias="otherField")
```

If the endpoint returns a scalar (single string) or reuses an existing model,
skip this step.

### Step 2: Register the endpoint

In `src/blockparty/client/_endpoints.py`, add an entry to `ENDPOINT_REGISTRY`:

```python
"get_new_thing": Endpoint(
    module="account",                     # Etherscan module
    action="getnewthings",                # Etherscan action
    shape=ResponseShape.LIST,             # LIST, SCALAR, OBJECT, or INTERNAL_TX
    model=NewThing,                       # Pydantic model (None for SCALAR)
    params=[
        ParamSpec("contractaddress", "contract_address"),  # api_name, python_name
        ParamSpec("address"),                              # same name in both
        *_PAGINATION,                                      # page + limit
        _SORT,                                             # sort
    ],
),
```

The `ParamSpec` handles name translation. The developer writes
`contract_address="0x..."`, the API receives `contractaddress=0x...`.
`_PAGINATION` expands to `[ParamSpec("page"), ParamSpec("offset", "limit")]`
so the developer writes `limit=10` and the API receives `offset=10`.

### Step 3: Add the method to the async client

In `src/blockparty/client/async_client.py`:

```python
async def get_new_thing(
    self,
    contract_address: str,
    address: str,
    page: int = 1,
    limit: int = 10,
    sort: Literal["asc", "desc"] = "asc",
    *,
    force_refresh: bool = False,
) -> ExplorerResponse[NewThing]:
    """Fetch new things for a contract and address."""
    return await self._execute(
        "get_new_thing",
        force_refresh=force_refresh,
        contract_address=contract_address,
        address=address,
        page=page,
        limit=limit,
        sort=sort,
    )
```

Then run `uv run tools/unasync.py` to regenerate the sync client.

The method signature is the entire IDE experience — autocomplete, type hints,
docstrings. The body is always a one-liner delegating to `_execute()` with
the registry key. Everything else (param mapping, rate limiting, fallback,
caching, provider stamping) happens automatically.

### Checklist

- [ ] Response model in `models/responses.py` (if new shape)
- [ ] Export the model from `models/__init__.py` and `__init__.py`
- [ ] Entry in `ENDPOINT_REGISTRY` in `client/_endpoints.py`
- [ ] Method on `AsyncBlockpartyClient` in `client/async_client.py`
- [ ] `uv run tools/unasync.py` to regenerate `SyncBlockpartyClient`
- [ ] Test in `tests/test_client_endpoints.py` (verify param mapping)
- [ ] Optionally: method on pool classes (if commonly used with multi-chain)

## Conventions

- **Python ≥ 3.10.** Use `X | Y` unions with `from __future__ import annotations`.
  No PEP 695 (`class Foo[T]`) — use `Generic[T]` + `TypeVar` for 3.10 compat.
- **Pydantic v2.** `model_config` not `class Config`.
- **Param naming.** Developer-facing: `start_block`, `contract_address`, `limit`.
  API-facing: `startblock`, `contractaddress`, `offset`.
- **Docstrings.** Google style on every public class and method. Sphinx reads these
  directly.
- **Tests.** Every test should exercise actual logic. Don't test string constants,
  Pydantic field defaults, or `repr` output.
