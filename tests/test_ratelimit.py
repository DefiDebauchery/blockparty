"""Tests for blockparty.ratelimit — budget, registry, tier helpers."""

from __future__ import annotations

import pytest

from blockparty.ratelimit.budget import RateLimitBudget
from blockparty.ratelimit.registry import RateLimitRegistry
from blockparty.ratelimit.tiers import (
    BlockscoutTier,
    CustomRateLimit,
    EtherscanTier,
    RoutescanTier,
    get_rpd,
    get_rps,
)


class TestTiers:
    @pytest.mark.parametrize("tier", [*EtherscanTier, *RoutescanTier, *BlockscoutTier])
    def test_every_tier_has_limits(self, tier):
        assert tier.rps > 0
        assert tier.rpd > 0

    def test_blockscout_plans(self):
        assert [(t.rps, t.rpd) for t in BlockscoutTier] == [
            (5, 5_000),
            (15, 166_666),
            (30, 833_333),
            (50, 5_000_000),
        ]


class TestGetRps:
    def test_none_returns_conservative_default(self):
        assert get_rps(None) == 5

    def test_from_tier_enum(self):
        assert get_rps(EtherscanTier.STANDARD) == 10

    def test_from_custom(self):
        assert get_rps(CustomRateLimit(rps=42, rpd=100_000)) == 42

    def test_get_rpd_from_tier(self):
        assert get_rpd(EtherscanTier.FREE) == 100_000


class TestRateLimitBudget:
    def test_initial_rps(self):
        b = RateLimitBudget(10)
        assert b.rps == 10.0

    def test_acquire_sync(self):
        b = RateLimitBudget(100)
        b.acquire_sync()  # Should not block with 100 tokens

    @pytest.mark.asyncio
    async def test_acquire_async(self):
        b = RateLimitBudget(100)
        await b.acquire()

    def test_update_from_headers(self):
        b = RateLimitBudget(5)
        b.update_from_headers(
            {
                "X-Ratelimit-Limit": "600",
                "X-Ratelimit-Remaining": "300",
                "X-Ratelimit-Reset": "60000",
            }
        )
        assert b.rps == 10.0  # 600 / 60

    def test_update_from_headers_ignores_missing(self):
        b = RateLimitBudget(5)
        b.update_from_headers({})
        assert b.rps == 5.0

    def test_update_from_headers_ignores_invalid(self):
        b = RateLimitBudget(5)
        b.update_from_headers(
            {
                "X-Ratelimit-Limit": "abc",
                "X-Ratelimit-Remaining": "1",
                "X-Ratelimit-Reset": "1000",
            }
        )
        assert b.rps == 5.0


class TestReservation:
    """Callers reserve tokens up front and sleep exactly long enough (FIFO, no herd)."""

    def test_waits_grow_linearly_once_burst_is_spent(self, monkeypatch):
        monkeypatch.setattr("blockparty.ratelimit.budget.time.monotonic", lambda: 100.0)
        b = RateLimitBudget(2)
        assert [b._reserve() for _ in range(5)] == [0.0, 0.0, 0.5, 1.0, 1.5]

    def test_refill_pays_down_debt(self, monkeypatch):
        now = [100.0]
        monkeypatch.setattr("blockparty.ratelimit.budget.time.monotonic", lambda: now[0])
        b = RateLimitBudget(2)
        for _ in range(4):
            b._reserve()  # tokens: 2 -> -2
        now[0] += 2.0  # +4 tokens -> 2 (capped at capacity)
        assert b._reserve() == 0.0

    async def test_async_and_sync_share_one_bucket(self, monkeypatch):
        monkeypatch.setattr("blockparty.ratelimit.budget.time.monotonic", lambda: 100.0)
        slept = []

        async def fake_sleep(s):
            slept.append(s)

        monkeypatch.setattr("blockparty.ratelimit.budget.asyncio.sleep", fake_sleep)
        b = RateLimitBudget(1)
        b.acquire_sync()  # consumes the only token without sleeping
        await b.acquire()
        assert slept == [1.0]

    def test_zero_limit_headers_ignored(self):
        b = RateLimitBudget(5)
        b.update_from_headers({"X-Ratelimit-Limit": "0", "X-Ratelimit-Remaining": "0", "X-Ratelimit-Reset": "1000"})
        assert b.rps == 5.0


class TestRateLimitRegistry:
    def test_same_key_returns_same_budget(self):
        reg = RateLimitRegistry()
        b1 = reg.get_or_create("etherscan", "KEY", EtherscanTier.STANDARD)
        b2 = reg.get_or_create("etherscan", "KEY", EtherscanTier.FREE)  # tier ignored
        assert b1 is b2

    def test_different_keys_return_different_budgets(self):
        reg = RateLimitRegistry()
        b1 = reg.get_or_create("etherscan", "KEY1")
        b2 = reg.get_or_create("etherscan", "KEY2")
        assert b1 is not b2

    def test_different_providers_return_different_budgets(self):
        reg = RateLimitRegistry()
        b1 = reg.get_or_create("etherscan", "KEY")
        b2 = reg.get_or_create("routescan", "KEY")
        assert b1 is not b2

    def test_none_key_is_valid(self):
        reg = RateLimitRegistry()
        b1 = reg.get_or_create("blockscout", None)
        b2 = reg.get_or_create("blockscout", None)
        assert b1 is b2
