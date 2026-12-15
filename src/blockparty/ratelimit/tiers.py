"""Provider rate limit tier definitions.

Each explorer provider has distinct pricing tiers with different rate limits.
These enums encode the known tiers so consumers can declare their plan and
get correct token bucket configuration automatically.

For enterprise or non-standard limits, :class:`CustomRateLimit` provides
an escape hatch.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class _Tier(Enum):
    """Shared behaviour for provider tier enums (``rps`` / ``rpd`` lookups)."""

    @property
    def rps(self) -> int:
        """Requests per second for this tier."""
        return _LIMITS[self][0]

    @property
    def rpd(self) -> int:
        """Requests per day for this tier."""
        return _LIMITS[self][1]


class EtherscanTier(_Tier):
    """Etherscan API plan tiers with their rate limits."""

    FREE = "free"  # 3 rps / 100K rpd
    LITE = "lite"  # 5 rps / 100K rpd
    STANDARD = "standard"  # 10 rps / 200K rpd
    ADVANCED = "advanced"  # 20 rps / 500K rpd
    PROFESSIONAL = "pro"  # 30 rps / 1M rpd


class RoutescanTier(_Tier):
    """Routescan API plan tiers with their rate limits."""

    ANONYMOUS = "anonymous"  # 2 rps / 10K rpd (no key)
    FREE = "free"  # 5 rps / 100K rpd
    STANDARD = "standard"  # 10 rps / 200K rpd
    ADVANCED = "advanced"  # 20 rps / 500K rpd
    PROFESSIONAL = "pro"  # 30 rps / 1M rpd
    PRO_PLUS = "pro_plus"  # 30 rps / 1.5M rpd


class BlockscoutTier(_Tier):
    """Blockscout API plan tiers (``api.blockscout.com``).

    Every plan, including Free, requires an API key.  Blockscout meters
    *credits* rather than requests (most calls cost 20), and only the Free
    allowance resets daily; paid allowances are monthly.  ``rpd`` is
    therefore an estimate: the plan's credits at 20 per call, with monthly
    allowances spread over 30 days.

    The tier also tells blockparty your plan, which decides the chains a
    credential may use: some need a paid plan.  A Blockscout credential
    without a tier is taken to be on ``FREE``, so on a paid plan, set it.

    Enterprise plans have custom limits; use :class:`CustomRateLimit`, which
    leaves the plan unknown, so every chain is tried.  Independently hosted
    Blockscout explorers set their own limits; leave ``tier`` unset (5 rps)
    or use :class:`CustomRateLimit` for those.
    """

    FREE = "free"  # 5 rps / 100K credits per day
    BUILDER = "builder"  # 15 rps / 100M credits per month
    PRO = "pro"  # 30 rps / 500M credits per month
    BUSINESS = "business"  # 50 rps / 3B credits per month


# (requests per second, requests per day) for every known tier.
_LIMITS: dict[_Tier, tuple[int, int]] = {
    EtherscanTier.FREE: (3, 100_000),
    EtherscanTier.LITE: (5, 100_000),
    EtherscanTier.STANDARD: (10, 200_000),
    EtherscanTier.ADVANCED: (20, 500_000),
    EtherscanTier.PROFESSIONAL: (30, 1_000_000),
    RoutescanTier.ANONYMOUS: (2, 10_000),
    RoutescanTier.FREE: (5, 100_000),
    RoutescanTier.STANDARD: (10, 200_000),
    RoutescanTier.ADVANCED: (20, 500_000),
    RoutescanTier.PROFESSIONAL: (30, 1_000_000),
    RoutescanTier.PRO_PLUS: (30, 1_500_000),
    # Blockscout rpd = credits / 20 per call; monthly allowances / 30 days.
    BlockscoutTier.FREE: (5, 5_000),
    BlockscoutTier.BUILDER: (15, 166_666),
    BlockscoutTier.PRO: (30, 833_333),
    BlockscoutTier.BUSINESS: (50, 5_000_000),
}


@dataclass(frozen=True)
class CustomRateLimit:
    """Escape hatch for enterprise plans or non-standard limits.

    Usage::

        client = AsyncBlockpartyClient(
            chain_id=8453,
            explorer_type="etherscan",
            api_key="...",
            tier=CustomRateLimit(rps=50, rpd=2_000_000),
        )
    """

    rps: int
    rpd: int


# Type alias for any tier specification.
TierSpec = EtherscanTier | RoutescanTier | BlockscoutTier | CustomRateLimit | None


def get_rps(tier: TierSpec) -> int:
    """Extract requests-per-second from any tier specification."""
    return 5 if tier is None else tier.rps  # 5 = conservative default


def get_rpd(tier: TierSpec) -> int:
    """Extract requests-per-day from any tier specification."""
    return 100_000 if tier is None else tier.rpd  # conservative default
