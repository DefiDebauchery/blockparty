"""Endpoint descriptors — define each API endpoint once.

Each :class:`Endpoint` captures the module, action, parameter specifications,
response shape, and optional Pydantic model.  The ``ENDPOINT_REGISTRY`` dict
maps public method names to their endpoint descriptors.

The :func:`build_call_kwargs` function translates Python keyword arguments
(using developer-friendly names like ``start_block``, ``limit``) into API
query parameter names (``startblock``, ``offset``).

:func:`parse_endpoint_response` validates a raw API payload into the
endpoint's response envelope, based on its :class:`ResponseShape`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any

from pydantic import BaseModel

from blockparty.backends._base import ExplorerBackend
from blockparty.client._params import prepare_list_param
from blockparty.models.responses import (
    AddressNFTInventory,
    AddressTokenBalance,
    BeaconWithdrawal,
    BlockReward,
    ChainListEntry,
    ContractCreation,
    ContractSourceCode,
    DailyStatistic,
    DepositTransaction,
    ERC20TokenTransfer,
    ERC721TokenTransfer,
    ERC1155TokenTransfer,
    EthPrice,
    EthSupply2,
    EventLog,
    ExplorerResponse,
    FundedBy,
    GasOracle,
    InternalTransaction,
    MinedBlock,
    NodeCount,
    NormalTransaction,
    ObjectResponse,
    PlasmaDeposit,
    ScalarResponse,
    TokenHolderEntry,
    TokenInfo,
    TopTokenHolder,
    TransactionReceiptStatus,
    TransactionStatus,
)

# ---------------------------------------------------------------------------
# Response shape enum
# ---------------------------------------------------------------------------


class ResponseShape(Enum):
    """How to parse the API response."""

    LIST = auto()
    SCALAR = auto()
    OBJECT = auto()
    INTERNAL_TX = auto()


# ---------------------------------------------------------------------------
# Parameter specification
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ParamSpec:
    """Describes one query-string parameter for an endpoint.

    Attributes:
        api_name: Name used in the query string (e.g. ``"contractaddress"``).
        python_name: Name used as the Python keyword argument.  Defaults to
            *api_name* when empty.  Allows developer-friendly aliases like
            ``limit`` for the API's ``offset`` param.
        max_items: If set, the parameter accepts ``str | list[str]`` with a
            max-items limit and is automatically comma-joined.
    """

    api_name: str
    python_name: str = ""
    max_items: int | None = None


# ---------------------------------------------------------------------------
# Endpoint descriptor
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Endpoint:
    """Declarative description of a single Etherscan API endpoint.

    Attributes:
        module: The API module (e.g. ``"account"``, ``"contract"``).
        action: The API action (e.g. ``"txlist"``).  ``"__dynamic__"``
            indicates the action is passed at call time (e.g. daily stats).
        shape: How the response ``result`` should be parsed.
        model: The Pydantic model for list/object responses.
        params: Ordered list of query parameters accepted by this endpoint.
    """

    module: str
    action: str
    shape: ResponseShape
    model: type[BaseModel] | None = None
    params: list[ParamSpec] = field(default_factory=list)

    # Derived once at definition time rather than on every request.
    specs_by_python_name: dict[str, ParamSpec] = field(init=False, repr=False, compare=False)
    response_type: type[BaseModel] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "specs_by_python_name", {ps.python_name or ps.api_name: ps for ps in self.params})
        object.__setattr__(self, "response_type", _envelope_for(self.shape, self.model))


def _envelope_for(shape: ResponseShape, model: type[BaseModel] | None) -> type[BaseModel]:
    """Resolve the (parametrized) response envelope class for an endpoint."""
    match shape:
        case ResponseShape.SCALAR:
            return ScalarResponse
        case ResponseShape.INTERNAL_TX:
            return ExplorerResponse[InternalTransaction]
        case ResponseShape.LIST:
            return ExplorerResponse[model] if model is not None else ExplorerResponse[dict[str, Any]]  # type: ignore[valid-type]
        case ResponseShape.OBJECT:
            if model is None:
                raise ValueError("OBJECT endpoints require a model")
            return ObjectResponse[model]  # type: ignore[valid-type]


# ---------------------------------------------------------------------------
# Build call kwargs
# ---------------------------------------------------------------------------


def build_call_kwargs(ep: Endpoint, kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """Translate Python kwargs into API query parameter names.

    Maps developer-friendly names (``start_block``, ``limit``) to API names
    (``startblock``, ``offset``).  Handles list-param validation and
    comma-joining.  Drops ``None`` values.

    The ``action`` kwarg overrides the endpoint's static action when
    present (used by daily stats with dynamic action).

    Returns:
        A flat dict of ``{api_param_name: value}`` ready for the backend's
        :meth:`~blockparty.backends.ExplorerBackendBase.build_request_params`.
    """
    params: dict[str, Any] = {"module": ep.module, "action": kwargs.get("action", ep.action)}

    for py_name, value in kwargs.items():
        if value is None or py_name == "action":
            continue

        spec = ep.specs_by_python_name.get(py_name)
        if spec is None:
            params[py_name] = value
            continue

        if spec.max_items is not None:
            value = prepare_list_param(value, max_items=spec.max_items, param_name=py_name)
        params[spec.api_name] = value

    return params


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------


def parse_endpoint_response(
    ep: Endpoint,
    data: dict[str, Any],
    backend: ExplorerBackend,
    request: Mapping[str, str] | None = None,
) -> Any:
    """Validate a raw API payload into the endpoint's response envelope.

    Raises the backend-classified :class:`~blockparty.exceptions.ExplorerAPIError`
    if the payload signals an error.

    Args:
        ep: The endpoint descriptor.
        data: The decoded JSON payload.
        backend: The backend that served it (error parsing / normalization).
        request: The query params that were sent.  Used to fill fields that
            providers omit because the caller already supplied them (e.g.
            Etherscan leaves ``hash`` out of ``txlistinternal&txhash=``
            results).
    """
    error = backend.parse_error(data)
    if error is not None:
        raise error

    result = data.get("result")
    match ep.shape:
        case ResponseShape.SCALAR:
            result = "" if result is None else str(result)
        case ResponseShape.OBJECT:
            result = {} if result is None else result
        case ResponseShape.LIST | ResponseShape.INTERNAL_TX:
            # String results (e.g. "No transactions found") mean "empty".
            if result is None or isinstance(result, str):
                result = []
            elif ep.shape is ResponseShape.INTERNAL_TX:
                result = [backend.normalize_internal_tx(item) for item in result]
                txhash = request.get("txhash") if request else None
                if txhash:
                    result = [item if "hash" in item else {**item, "hash": txhash} for item in result]

    return ep.response_type.model_validate(
        {
            "status": data.get("status"),
            "message": data.get("message", "OK"),
            "result": result,
        }
    )


# ---------------------------------------------------------------------------
# Reusable parameter groups
# ---------------------------------------------------------------------------

_PAGINATION = [ParamSpec("page"), ParamSpec("offset", "limit")]
_SORT = ParamSpec("sort")
_BLOCK_RANGE = [
    ParamSpec("startblock", "start_block"),
    ParamSpec("endblock", "end_block"),
]
_TX_LIST_COMMON = [*_BLOCK_RANGE, *_PAGINATION, _SORT]


# ---------------------------------------------------------------------------
# Endpoint registry — every public method name → Endpoint
# ---------------------------------------------------------------------------

ENDPOINT_REGISTRY: dict[str, Endpoint] = {
    # -- Account -----------------------------------------------------------
    "get_normal_transactions": Endpoint(
        module="account",
        action="txlist",
        shape=ResponseShape.LIST,
        model=NormalTransaction,
        params=[ParamSpec("address"), *_TX_LIST_COMMON],
    ),
    "get_internal_transactions": Endpoint(
        module="account",
        action="txlistinternal",
        shape=ResponseShape.INTERNAL_TX,
        params=[ParamSpec("address"), *_TX_LIST_COMMON],
    ),
    "get_internal_transactions_by_hash": Endpoint(
        module="account",
        action="txlistinternal",
        shape=ResponseShape.INTERNAL_TX,
        params=[ParamSpec("txhash")],
    ),
    "get_internal_transactions_by_block_range": Endpoint(
        module="account",
        action="txlistinternal",
        shape=ResponseShape.INTERNAL_TX,
        params=[*_BLOCK_RANGE, *_PAGINATION, _SORT],
    ),
    "get_erc20_token_transfers": Endpoint(
        module="account",
        action="tokentx",
        shape=ResponseShape.LIST,
        model=ERC20TokenTransfer,
        params=[
            ParamSpec("contractaddress", "contract_address"),
            ParamSpec("address"),
            *_TX_LIST_COMMON,
        ],
    ),
    "get_erc721_token_transfers": Endpoint(
        module="account",
        action="tokennfttx",
        shape=ResponseShape.LIST,
        model=ERC721TokenTransfer,
        params=[
            ParamSpec("contractaddress", "contract_address"),
            ParamSpec("address"),
            *_TX_LIST_COMMON,
        ],
    ),
    "get_erc1155_token_transfers": Endpoint(
        module="account",
        action="token1155tx",
        shape=ResponseShape.LIST,
        model=ERC1155TokenTransfer,
        params=[
            ParamSpec("contractaddress", "contract_address"),
            ParamSpec("address"),
            *_TX_LIST_COMMON,
        ],
    ),
    "get_balance": Endpoint(
        module="account",
        action="balance",
        shape=ResponseShape.SCALAR,
        params=[
            ParamSpec("address", max_items=20),
            ParamSpec("tag"),
        ],
    ),
    "get_historical_balance": Endpoint(
        module="account",
        action="balancehistory",
        shape=ResponseShape.SCALAR,
        params=[ParamSpec("address"), ParamSpec("blockno", "block_no")],
    ),
    "get_address_token_balance": Endpoint(
        module="account",
        action="addresstokenbalance",
        shape=ResponseShape.LIST,
        model=AddressTokenBalance,
        params=[ParamSpec("address"), *_PAGINATION],
    ),
    "get_address_nft_inventory": Endpoint(
        module="account",
        action="addresstokennftinventory",
        shape=ResponseShape.LIST,
        model=AddressNFTInventory,
        params=[ParamSpec("address"), ParamSpec("contractaddress", "contract_address"), *_PAGINATION],
    ),
    "get_mined_blocks": Endpoint(
        module="account",
        action="getminedblocks",
        shape=ResponseShape.LIST,
        model=MinedBlock,
        params=[ParamSpec("address"), ParamSpec("blocktype", "block_type"), *_PAGINATION],
    ),
    "get_beacon_withdrawals": Endpoint(
        module="account",
        action="txsBeaconWithdrawal",
        shape=ResponseShape.LIST,
        model=BeaconWithdrawal,
        params=[ParamSpec("address"), *_TX_LIST_COMMON],
    ),
    "get_funded_by": Endpoint(
        module="account",
        action="fundedby",
        shape=ResponseShape.OBJECT,
        model=FundedBy,
        params=[ParamSpec("address")],
    ),
    "get_deposit_transactions": Endpoint(
        module="account",
        action="getdeposittxs",
        shape=ResponseShape.LIST,
        model=DepositTransaction,
        params=[ParamSpec("address"), *_PAGINATION, _SORT],
    ),
    "get_withdrawal_transactions": Endpoint(
        module="account",
        action="getwithdrawaltxs",
        shape=ResponseShape.LIST,
        model=None,
        params=[ParamSpec("address"), *_PAGINATION, _SORT],
    ),
    "get_plasma_deposits": Endpoint(
        module="account",
        action="txnbridge",
        shape=ResponseShape.LIST,
        model=PlasmaDeposit,
        params=[ParamSpec("address"), *_PAGINATION],
    ),
    # -- Contract ----------------------------------------------------------
    "get_contract_abi": Endpoint(
        module="contract",
        action="getabi",
        shape=ResponseShape.SCALAR,
        params=[ParamSpec("address")],
    ),
    "get_contract_source_code": Endpoint(
        module="contract",
        action="getsourcecode",
        shape=ResponseShape.LIST,
        model=ContractSourceCode,
        params=[ParamSpec("address")],
    ),
    "get_contract_creation": Endpoint(
        module="contract",
        action="getcontractcreation",
        shape=ResponseShape.LIST,
        model=ContractCreation,
        params=[ParamSpec("contractaddresses", "contract_addresses", max_items=5)],
    ),
    # -- Transaction -------------------------------------------------------
    "get_transaction_status": Endpoint(
        module="transaction",
        action="getstatus",
        shape=ResponseShape.OBJECT,
        model=TransactionStatus,
        params=[ParamSpec("txhash")],
    ),
    "get_transaction_receipt_status": Endpoint(
        module="transaction",
        action="gettxreceiptstatus",
        shape=ResponseShape.OBJECT,
        model=TransactionReceiptStatus,
        params=[ParamSpec("txhash")],
    ),
    # -- Block -------------------------------------------------------------
    "get_block_reward": Endpoint(
        module="block",
        action="getblockreward",
        shape=ResponseShape.OBJECT,
        model=BlockReward,
        params=[ParamSpec("blockno", "block_no")],
    ),
    "get_block_countdown": Endpoint(
        module="block",
        action="getblockcountdown",
        shape=ResponseShape.SCALAR,
        params=[ParamSpec("blockno", "block_no")],
    ),
    "get_block_no_by_time": Endpoint(
        module="block",
        action="getblocknobytime",
        shape=ResponseShape.SCALAR,
        params=[ParamSpec("timestamp"), ParamSpec("closest")],
    ),
    # -- Logs --------------------------------------------------------------
    "get_logs": Endpoint(
        module="logs",
        action="getLogs",
        shape=ResponseShape.LIST,
        model=EventLog,
        params=[
            ParamSpec("address"),
            ParamSpec("fromBlock", "from_block"),
            ParamSpec("toBlock", "to_block"),
            ParamSpec("topic0"),
            ParamSpec("topic1"),
            ParamSpec("topic2"),
            ParamSpec("topic3"),
            ParamSpec("topic0_1_opr"),
            ParamSpec("topic0_2_opr"),
            ParamSpec("topic0_3_opr"),
            ParamSpec("topic1_2_opr"),
            ParamSpec("topic1_3_opr"),
            ParamSpec("topic2_3_opr"),
            *_PAGINATION,
        ],
    ),
    # -- Token -------------------------------------------------------------
    "get_token_balance": Endpoint(
        module="account",
        action="tokenbalance",
        shape=ResponseShape.SCALAR,
        params=[ParamSpec("contractaddress", "contract_address"), ParamSpec("address"), ParamSpec("tag")],
    ),
    "get_historical_token_balance": Endpoint(
        module="account",
        action="tokenbalancehistory",
        shape=ResponseShape.SCALAR,
        params=[
            ParamSpec("contractaddress", "contract_address"),
            ParamSpec("address"),
            ParamSpec("blockno", "block_no"),
        ],
    ),
    "get_token_supply": Endpoint(
        module="stats",
        action="tokensupply",
        shape=ResponseShape.SCALAR,
        params=[ParamSpec("contractaddress", "contract_address")],
    ),
    "get_historical_token_supply": Endpoint(
        module="stats",
        action="tokensupplyhistory",
        shape=ResponseShape.SCALAR,
        params=[ParamSpec("contractaddress", "contract_address"), ParamSpec("blockno", "block_no")],
    ),
    "get_token_holder_list": Endpoint(
        module="token",
        action="tokenholderlist",
        shape=ResponseShape.LIST,
        model=TokenHolderEntry,
        params=[ParamSpec("contractaddress", "contract_address"), *_PAGINATION],
    ),
    "get_token_holder_count": Endpoint(
        module="token",
        action="tokenholdercount",
        shape=ResponseShape.SCALAR,
        params=[ParamSpec("contractaddress", "contract_address")],
    ),
    "get_token_info": Endpoint(
        module="token",
        action="tokeninfo",
        shape=ResponseShape.LIST,
        model=TokenInfo,
        params=[ParamSpec("contractaddress", "contract_address")],
    ),
    "get_top_token_holders": Endpoint(
        module="token",
        action="topholders",
        shape=ResponseShape.LIST,
        model=TopTokenHolder,
        params=[ParamSpec("contractaddress", "contract_address"), *_PAGINATION],
    ),
    # -- Gas ---------------------------------------------------------------
    "get_gas_oracle": Endpoint(
        module="gastracker",
        action="gasoracle",
        shape=ResponseShape.OBJECT,
        model=GasOracle,
        params=[],
    ),
    "get_gas_estimate": Endpoint(
        module="gastracker",
        action="gasestimate",
        shape=ResponseShape.SCALAR,
        params=[ParamSpec("gasprice", "gas_price")],
    ),
    # -- Stats -------------------------------------------------------------
    "get_eth_price": Endpoint(
        module="stats",
        action="ethprice",
        shape=ResponseShape.OBJECT,
        model=EthPrice,
        params=[],
    ),
    "get_eth_supply": Endpoint(
        module="stats",
        action="ethsupply",
        shape=ResponseShape.SCALAR,
        params=[],
    ),
    "get_eth_supply2": Endpoint(
        module="stats",
        action="ethsupply2",
        shape=ResponseShape.OBJECT,
        model=EthSupply2,
        params=[],
    ),
    "get_node_count": Endpoint(
        module="stats",
        action="nodecount",
        shape=ResponseShape.OBJECT,
        model=NodeCount,
        params=[],
    ),
    "get_daily_stats": Endpoint(
        module="stats",
        action="__dynamic__",
        shape=ResponseShape.LIST,
        model=DailyStatistic,
        params=[
            ParamSpec("startdate", "start_date"),
            ParamSpec("enddate", "end_date"),
            _SORT,
        ],
    ),
    "get_chain_size": Endpoint(
        module="stats",
        action="chainsize",
        shape=ResponseShape.LIST,
        model=DailyStatistic,
        params=[
            ParamSpec("startdate", "start_date"),
            ParamSpec("enddate", "end_date"),
            ParamSpec("clienttype", "client_type"),
            ParamSpec("syncmode", "sync_mode"),
            _SORT,
        ],
    ),
    "get_eth_daily_price": Endpoint(
        module="stats",
        action="ethdailyprice",
        shape=ResponseShape.LIST,
        model=DailyStatistic,
        params=[
            ParamSpec("startdate", "start_date"),
            ParamSpec("enddate", "end_date"),
            _SORT,
        ],
    ),
    "get_chainlist": Endpoint(
        module="chainlist",
        action="chainlist",
        shape=ResponseShape.LIST,
        model=ChainListEntry,
        params=[],
    ),
}
