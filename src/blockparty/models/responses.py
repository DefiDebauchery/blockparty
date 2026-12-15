"""Normalized response models for block explorer APIs.

All numeric-string fields from the raw API responses are coerced to native
Python ``int`` via :data:`~blockparty._types.CoercedInt`.  Field names are
normalized across providers (e.g., Blockscout's ``transactionHash`` becomes
``hash``).

Normalization of provider-specific field names happens in each
:class:`~blockparty.backends._base.ExplorerBackend` *before* Pydantic
validation, so these models represent the unified schema.
"""

from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from blockparty._types import CoercedInt, ExplorerType, OptionalCoercedInt

T = TypeVar("T")

# ---------------------------------------------------------------------------
# Generic response envelope
# ---------------------------------------------------------------------------


class _Envelope(BaseModel):
    """Fields shared by every response envelope.

    ``status`` is present on Etherscan and Routescan (``"1"`` for success,
    ``"0"`` for error) but absent on Blockscout.

    ``provider`` is set by the client after a successful API call and
    indicates which explorer backend actually served the response.  It is
    ``None`` when the response was constructed directly (e.g. in tests).
    """

    status: str | None = None
    message: str
    provider: ExplorerType | None = None


class ExplorerResponse(_Envelope, Generic[T]):
    """Wrapper for API responses whose ``result`` is a list of records."""

    result: list[T]


class ScalarResponse(_Envelope):
    """Wrapper for API responses whose ``result`` is a single scalar value."""

    result: str


class ObjectResponse(_Envelope, Generic[T]):
    """Wrapper for API responses whose ``result`` is a single object."""

    result: T


class _Record(BaseModel):
    """Base for result records: accept both API aliases and Python field names."""

    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)


# ---------------------------------------------------------------------------
# Account module
# ---------------------------------------------------------------------------


class NormalTransaction(_Record):
    """A normal (external) transaction."""

    block_number: CoercedInt = Field(alias="blockNumber")
    block_hash: str = Field(alias="blockHash")
    timestamp: CoercedInt = Field(alias="timeStamp")
    hash: str
    nonce: CoercedInt
    transaction_index: CoercedInt = Field(alias="transactionIndex")
    from_address: str = Field(alias="from")
    to_address: str = Field(alias="to")
    value: CoercedInt
    gas: CoercedInt
    gas_price: CoercedInt = Field(alias="gasPrice")
    input: str
    method_id: str = Field(default="", alias="methodId")
    function_name: str = Field(default="", alias="functionName")
    contract_address: str = Field(alias="contractAddress")
    cumulative_gas_used: CoercedInt = Field(alias="cumulativeGasUsed")
    txreceipt_status: str = Field(default="", alias="txreceipt_status")
    gas_used: CoercedInt = Field(alias="gasUsed")
    confirmations: CoercedInt
    is_error: bool = Field(alias="isError")


class InternalTransaction(_Record):
    """A normalized internal (trace) transaction from any explorer backend.

    Fields present on all providers are required.  Fields that are
    provider-specific (``trace_id`` for Etherscan/Routescan, ``index`` for
    Blockscout) are optional.
    """

    block_number: CoercedInt = Field(alias="blockNumber")
    timestamp: CoercedInt = Field(alias="timeStamp")
    hash: str = Field(description="Transaction hash. Sourced from 'hash' (ES/RS) or 'transactionHash' (BS).")
    from_address: str = Field(alias="from")
    to_address: str = Field(alias="to")
    value: CoercedInt = Field(description="Value transferred in wei.")
    contract_address: str = Field(alias="contractAddress")
    input: str
    type: str = Field(
        description="Internal call type (e.g., 'call', 'delegatecall'). Sourced from 'type' (ES/RS) or 'callType' (BS)."
    )
    gas: CoercedInt
    gas_used: OptionalCoercedInt = Field(
        default=None,
        alias="gasUsed",
        description="Gas used, or None if the provider doesn't report it (e.g. for a call whose parent reverted).",
    )
    is_error: bool = Field(alias="isError")
    error_code: str = Field(alias="errCode")

    # Provider-specific — NOT analogous to each other
    trace_id: str | None = Field(default=None, alias="traceId")
    """Etherscan / Routescan only.  Hierarchical trace identifier (e.g., ``"0_1_1"``)."""

    index: str | None = Field(default=None)
    """Blockscout only.  Positional index of the internal transaction."""


class ERC20TokenTransfer(_Record):
    """An ERC-20 token transfer event."""

    block_number: CoercedInt = Field(alias="blockNumber")
    timestamp: CoercedInt = Field(alias="timeStamp")
    hash: str
    nonce: CoercedInt
    block_hash: str = Field(alias="blockHash")
    from_address: str = Field(alias="from")
    contract_address: str = Field(alias="contractAddress")
    to_address: str = Field(alias="to")
    value: CoercedInt
    token_name: str = Field(alias="tokenName")
    token_symbol: str = Field(alias="tokenSymbol")
    token_decimal: CoercedInt = Field(alias="tokenDecimal")
    transaction_index: CoercedInt = Field(alias="transactionIndex")
    gas: CoercedInt
    gas_price: CoercedInt = Field(alias="gasPrice")
    gas_used: CoercedInt = Field(alias="gasUsed")
    cumulative_gas_used: CoercedInt = Field(alias="cumulativeGasUsed")
    input: str
    method_id: str = Field(default="", alias="methodId")
    function_name: str = Field(default="", alias="functionName")
    confirmations: CoercedInt


class ERC721TokenTransfer(_Record):
    """An ERC-721 (NFT) token transfer event."""

    block_number: CoercedInt = Field(alias="blockNumber")
    timestamp: CoercedInt = Field(alias="timeStamp")
    hash: str
    nonce: CoercedInt
    block_hash: str = Field(alias="blockHash")
    from_address: str = Field(alias="from")
    contract_address: str = Field(alias="contractAddress")
    to_address: str = Field(alias="to")
    token_id: str = Field(alias="tokenID")
    token_name: str = Field(alias="tokenName")
    token_symbol: str = Field(alias="tokenSymbol")
    token_decimal: CoercedInt = Field(alias="tokenDecimal")
    transaction_index: CoercedInt = Field(alias="transactionIndex")
    gas: CoercedInt
    gas_price: CoercedInt = Field(alias="gasPrice")
    gas_used: CoercedInt = Field(alias="gasUsed")
    cumulative_gas_used: CoercedInt = Field(alias="cumulativeGasUsed")
    input: str
    method_id: str = Field(default="", alias="methodId")
    function_name: str = Field(default="", alias="functionName")
    confirmations: CoercedInt


class ERC1155TokenTransfer(_Record):
    """An ERC-1155 token transfer event."""

    block_number: CoercedInt = Field(alias="blockNumber")
    timestamp: CoercedInt = Field(alias="timeStamp")
    hash: str
    nonce: CoercedInt
    block_hash: str = Field(alias="blockHash")
    transaction_index: CoercedInt = Field(alias="transactionIndex")
    gas: CoercedInt
    gas_price: CoercedInt = Field(alias="gasPrice")
    gas_used: CoercedInt = Field(alias="gasUsed")
    cumulative_gas_used: CoercedInt = Field(alias="cumulativeGasUsed")
    input: str
    method_id: str = Field(default="", alias="methodId")
    function_name: str = Field(default="", alias="functionName")
    contract_address: str = Field(alias="contractAddress")
    from_address: str = Field(alias="from")
    to_address: str = Field(alias="to")
    token_id: str = Field(alias="tokenID")
    token_value: CoercedInt = Field(alias="tokenValue")
    token_name: str = Field(alias="tokenName")
    token_symbol: str = Field(alias="tokenSymbol")
    confirmations: CoercedInt


class AddressTokenBalance(_Record):
    """ERC-20 token holding for an address."""

    token_address: str = Field(alias="TokenAddress")
    token_name: str = Field(alias="TokenName")
    token_symbol: str = Field(alias="TokenSymbol")
    token_quantity: str = Field(alias="TokenQuantity")
    token_divisor: str = Field(alias="TokenDivisor")
    token_price_usd: str = Field(default="", alias="TokenPriceUSD")


class AddressNFTInventory(_Record):
    """ERC-721 token inventory entry."""

    token_address: str = Field(alias="TokenAddress")
    token_id: str = Field(alias="TokenId")


class MinedBlock(_Record):
    """A block validated by an address."""

    block_number: CoercedInt = Field(alias="blockNumber")
    timestamp: CoercedInt = Field(alias="timeStamp")
    block_reward: str = Field(alias="blockReward")


class BeaconWithdrawal(_Record):
    """A beacon chain withdrawal transaction."""

    withdrawal_index: CoercedInt = Field(alias="withdrawalIndex")
    validator_index: CoercedInt = Field(alias="validatorIndex")
    address: str
    amount: CoercedInt
    block_number: CoercedInt = Field(alias="blockNumber")
    timestamp: CoercedInt


class FundedBy(_Record):
    """Address funding origin info."""

    block: CoercedInt
    timestamp: CoercedInt = Field(alias="timeStamp")
    funding_address: str = Field(alias="fundingAddress")
    funding_txn: str = Field(alias="fundingTxn")
    value: CoercedInt


class DepositTransaction(_Record):
    """A deposit transaction (L2 chains)."""

    block_number: CoercedInt = Field(alias="blockNumber")
    timestamp: CoercedInt = Field(alias="timeStamp")
    block_hash: str = Field(alias="blockHash")
    hash: str
    nonce: CoercedInt
    from_address: str = Field(alias="from")
    to_address: str = Field(alias="to")
    value: CoercedInt
    gas: CoercedInt
    gas_price: CoercedInt = Field(alias="gasPrice")
    input: str
    cumulative_gas_used: CoercedInt = Field(alias="cumulativeGasUsed")
    gas_used: CoercedInt = Field(alias="gasUsed")
    is_error: str = Field(alias="isError")
    txreceipt_status: str = Field(default="", alias="txreceipt_status")


class PlasmaDeposit(_Record):
    """A Plasma deposit transaction."""

    hash: str
    block_number: CoercedInt = Field(alias="blockNumber")
    timestamp: CoercedInt = Field(alias="timeStamp")
    from_address: str = Field(alias="from")
    address: str
    amount: CoercedInt
    token_name: str = Field(alias="tokenName")
    symbol: str
    contract_address: str = Field(alias="contractAddress")
    divisor: str


# ---------------------------------------------------------------------------
# Contract module
# ---------------------------------------------------------------------------


class ContractCreation(_Record):
    """Contract creator and creation tx info."""

    contract_address: str = Field(alias="contractAddress")
    contract_creator: str = Field(alias="contractCreator")
    tx_hash: str = Field(alias="txHash")
    block_number: CoercedInt = Field(alias="blockNumber")
    timestamp: CoercedInt
    contract_factory: str = Field(default="", alias="contractFactory")
    creation_bytecode: str = Field(default="", alias="creationBytecode")


class ContractSourceCode(_Record):
    """Verified contract source code information."""

    source_code: str = Field(alias="SourceCode")
    abi: str = Field(alias="ABI")
    contract_name: str = Field(alias="ContractName")
    compiler_version: str = Field(alias="CompilerVersion")
    compiler_type: str = Field(default="", alias="CompilerType")
    optimization_used: str = Field(alias="OptimizationUsed")
    runs: CoercedInt = Field(alias="Runs")
    constructor_arguments: str = Field(alias="ConstructorArguments")
    evm_version: str = Field(alias="EVMVersion")
    library: str = Field(alias="Library")
    license_type: str = Field(alias="LicenseType")
    proxy: str = Field(alias="Proxy")
    implementation: str = Field(alias="Implementation")
    swarm_source: str = Field(default="", alias="SwarmSource")


# ---------------------------------------------------------------------------
# Transaction module
# ---------------------------------------------------------------------------


class TransactionStatus(_Record):
    """Contract execution status for a transaction."""

    is_error: str = Field(alias="isError")
    err_description: str = Field(default="", alias="errDescription")


class TransactionReceiptStatus(_Record):
    """Transaction receipt status."""

    status: str


# ---------------------------------------------------------------------------
# Block module
# ---------------------------------------------------------------------------


class BlockReward(_Record):
    """Block and uncle rewards."""

    block_number: CoercedInt = Field(alias="blockNumber")
    timestamp: CoercedInt = Field(alias="timeStamp")
    block_miner: str = Field(alias="blockMiner")
    block_reward: str = Field(alias="blockReward")
    uncles: list[dict[str, str]]
    uncle_inclusion_reward: str = Field(alias="uncleInclusionReward")


# ---------------------------------------------------------------------------
# Logs module
# ---------------------------------------------------------------------------


class EventLog(_Record):
    """An event log entry."""

    address: str
    topics: list[str]
    data: str
    block_number: CoercedInt = Field(alias="blockNumber")
    block_hash: str = Field(alias="blockHash")
    timestamp: CoercedInt = Field(alias="timeStamp")
    gas_price: CoercedInt = Field(alias="gasPrice")
    gas_used: CoercedInt = Field(alias="gasUsed")
    log_index: CoercedInt = Field(alias="logIndex")
    transaction_hash: str = Field(alias="transactionHash")
    transaction_index: CoercedInt = Field(alias="transactionIndex")


# ---------------------------------------------------------------------------
# Gas tracker module
# ---------------------------------------------------------------------------


class GasOracle(_Record):
    """Current gas price recommendations."""

    last_block: str = Field(alias="LastBlock")
    safe_gas_price: str = Field(alias="SafeGasPrice")
    propose_gas_price: str = Field(alias="ProposeGasPrice")
    fast_gas_price: str = Field(alias="FastGasPrice")
    suggest_base_fee: str = Field(default="", alias="suggestBaseFee")
    gas_used_ratio: str = Field(default="", alias="gasUsedRatio")


# ---------------------------------------------------------------------------
# Stats module
# ---------------------------------------------------------------------------


class EthPrice(_Record):
    """Current native token price."""

    ethbtc: str
    ethbtc_timestamp: str
    ethusd: str
    ethusd_timestamp: str


class EthSupply2(_Record):
    """Extended Ether supply info."""

    eth_supply: str = Field(alias="EthSupply")
    eth2_staking: str = Field(alias="Eth2Staking")
    burnt_fees: str = Field(alias="BurntFees")
    withdrawn_total: str = Field(alias="WithdrawnTotal")


class NodeCount(_Record):
    """Total Ethereum node count."""

    utc_date: str = Field(alias="UTCDate")
    total_node_count: CoercedInt = Field(alias="TotalNodeCount")


class DailyStatistic(_Record):
    """Generic daily statistic entry used by multiple stats endpoints.

    The ``value`` field contains the stat-specific metric.  Use the endpoint
    context to interpret what it represents (block size, gas price, etc.).
    """

    model_config = ConfigDict(extra="allow")

    utc_date: str = Field(alias="UTCDate")
    unix_timestamp: CoercedInt = Field(alias="unixTimeStamp")


class ChainListEntry(_Record):
    """A chain from the Etherscan chainlist endpoint."""

    chainname: str
    chainid: str
    blockexplorer: str
    apiurl: str
    status: str
    comment: str = ""


# ---------------------------------------------------------------------------
# Token module
# ---------------------------------------------------------------------------


class TokenHolderEntry(_Record):
    """A token holder from the token holder list endpoint."""

    token_holder_address: str = Field(alias="TokenHolderAddress")
    token_holder_quantity: str = Field(alias="TokenHolderQuantity")


class TopTokenHolder(_Record):
    """A top token holder entry."""

    token_holder_address: str = Field(alias="TokenHolderAddress")
    token_holder_quantity: str = Field(alias="TokenHolderQuantity")
    token_holder_address_type: str = Field(default="", alias="TokenHolderAddressType")


class TokenInfo(_Record):
    """Token project information and social links."""

    contract_address: str = Field(alias="contractAddress")
    token_name: str = Field(alias="tokenName")
    symbol: str
    divisor: str
    token_type: str = Field(alias="tokenType")
    total_supply: str = Field(alias="totalSupply")
    blue_checkmark: str = Field(default="", alias="blueCheckmark")
    description: str = ""
    website: str = ""
    email: str = ""
    blog: str = ""
    reddit: str = ""
    slack: str = ""
    facebook: str = ""
    twitter: str = ""
    bitcointalk: str = ""
    github: str = ""
    telegram: str = ""
    wechat: str = ""
    linkedin: str = ""
    discord: str = ""
    whitepaper: str = ""
    token_price_usd: str = Field(default="", alias="tokenPriceUSD")
    image: str = ""
