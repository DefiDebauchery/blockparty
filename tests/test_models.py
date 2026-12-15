"""Tests for blockparty.models.responses — Pydantic model validation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from blockparty.models.responses import (
    BeaconWithdrawal,
    EthPrice,
    ExplorerResponse,
    InternalTransaction,
    ObjectResponse,
    ScalarResponse,
)


class TestInternalTransaction:
    def test_parse_etherscan_format(self):
        tx = InternalTransaction.model_validate(
            {
                "blockNumber": "100",
                "timeStamp": "1000",
                "hash": "0xabc",
                "from": "0xA",
                "to": "0xB",
                "value": "1000000",
                "contractAddress": "",
                "input": "",
                "type": "call",
                "gas": "21000",
                "gasUsed": "21000",
                "isError": "0",
                "errCode": "",
                "traceId": "0_1",
            }
        )
        assert tx.block_number == 100
        assert tx.from_address == "0xA"
        assert tx.value == 1000000
        assert tx.is_error is False
        assert tx.trace_id == "0_1"

    def test_hex_coercion(self):
        tx = InternalTransaction.model_validate(
            {
                "blockNumber": "0xc48174",
                "timeStamp": "0x60f9ce56",
                "hash": "0x1",
                "from": "0xA",
                "to": "0xB",
                "value": "0x0",
                "contractAddress": "",
                "input": "",
                "type": "call",
                "gas": "0x5208",
                "gasUsed": "0x5208",
                "isError": "0",
                "errCode": "",
            }
        )
        assert tx.block_number == 12_878_196
        assert tx.gas == 21000
        assert tx.gas_used == 21000

    @pytest.mark.parametrize("gas_used", ["", "  ", None, "missing"])
    def test_unreported_gas_used_is_none(self, gas_used):
        """Etherscan leaves gasUsed blank for a call whose parent reverted."""
        row = {
            "blockNumber": "26599775",
            "timeStamp": "1765369439",
            "hash": "0xe681",
            "from": "0x5567",
            "to": "0x4200000000000000000000000000000000000006",
            "value": "0",
            "contractAddress": "",
            "input": "",
            "type": "call",
            "gas": "54884",
            "gasUsed": gas_used,
            "isError": "1",
            "errCode": "Parent reverted",
        }
        if gas_used == "missing":
            del row["gasUsed"]
        tx = InternalTransaction.model_validate(row)
        assert tx.gas_used is None
        assert tx.gas == 54884
        assert tx.is_error is True

    def test_blank_required_int_still_fails(self):
        """Only fields providers are known to leave blank accept it."""
        with pytest.raises(ValidationError):
            InternalTransaction.model_validate(
                {
                    "blockNumber": "",
                    "timeStamp": "1",
                    "hash": "0x1",
                    "from": "0xA",
                    "to": "0xB",
                    "value": "0",
                    "contractAddress": "",
                    "input": "",
                    "type": "call",
                    "gas": "1",
                    "gasUsed": "1",
                    "isError": "0",
                    "errCode": "",
                }
            )


class TestResponseEnvelopes:
    def test_explorer_response_with_list(self):
        resp = ExplorerResponse[InternalTransaction].model_validate(
            {
                "status": "1",
                "message": "OK",
                "result": [
                    {
                        "blockNumber": "100",
                        "timeStamp": "1000",
                        "hash": "0x1",
                        "from": "0xA",
                        "to": "0xB",
                        "value": "0",
                        "contractAddress": "",
                        "input": "",
                        "type": "call",
                        "gas": "21000",
                        "gasUsed": "21000",
                        "isError": "0",
                        "errCode": "",
                    }
                ],
            }
        )
        assert len(resp.result) == 1

    def test_scalar_response(self):
        assert ScalarResponse.model_validate({"status": "1", "message": "OK", "result": "12345"}).result == "12345"

    def test_object_response(self):
        resp = ObjectResponse[EthPrice].model_validate(
            {
                "status": "1",
                "message": "OK",
                "result": {"ethbtc": "0.05", "ethbtc_timestamp": "1", "ethusd": "3000", "ethusd_timestamp": "1"},
            }
        )
        assert resp.result.ethusd == "3000"

    def test_beacon_withdrawal(self):
        bw = BeaconWithdrawal.model_validate(
            {
                "withdrawalIndex": "13",
                "validatorIndex": "117823",
                "address": "0xABC",
                "amount": "3402931175",
                "blockNumber": "17034877",
                "timestamp": "1681338599",
            }
        )
        assert bw.withdrawal_index == 13
        assert bw.amount == 3402931175
