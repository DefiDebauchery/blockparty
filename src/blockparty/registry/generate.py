"""CLI script to regenerate the bundled chain registry snapshot.

Usage (from a source checkout)::

    uv run -m blockparty.registry.generate

Fetches chain data from Etherscan, Routescan (mainnet + testnet), and
Blockscout APIs, routes Blockscout's own chains through
``api.blockscout.com`` (noting which need a paid plan), merges the
results, applies Routescan vanity hostnames, and writes:
  - ``src/blockparty/registry/data/chains.json``
  - ``SUPPORTED_CHAINS.md``
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sized
from pathlib import Path
from typing import TypeVar

import aiohttp

from blockparty.registry.sources import (
    apply_blockscout_api,
    apply_blockscout_plans,
    fetch_blockscout_api_chain_ids,
    fetch_blockscout_chains,
    fetch_blockscout_plan_restrictions,
    fetch_etherscan_chains,
    fetch_routescan_chains,
    fetch_routescan_vanity_urls,
    merge_chain_entries,
)

T = TypeVar("T", bound=Sized)

DATA_DIR = Path(__file__).parent / "data"
CHAINS_JSON = DATA_DIR / "chains.json"

# Find project root (for SUPPORTED_CHAINS.md) — walk up from this file.
_PROJECT_ROOT = Path(__file__).resolve().parents[3]  # src/blockparty/registry → project root


def _report(label: str, result: T | BaseException) -> T | None:
    """Print the outcome of one fetch; a failed source is skipped, not fatal."""
    if isinstance(result, BaseException):
        print(f"  ✗ Fetching {label} failed: {result}")
        return None
    print(f"  ✓ Fetched {len(result)} {label}")
    return result


async def _generate() -> None:
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_10_10)"}
    async with aiohttp.ClientSession(headers=headers) as session:
        # ------------------------------------------------------------------
        # 1. Fetch from all sources concurrently (a failed source is skipped)
        # ------------------------------------------------------------------
        print("Fetching chain data...")
        # Two groups, because asyncio.gather() is only typed for up to six awaitables.
        (
            (etherscan, routescan_main, routescan_test, blockscout, vanity),
            (blockscout_api, blockscout_plans),
        ) = await asyncio.gather(
            asyncio.gather(
                fetch_etherscan_chains(session),
                fetch_routescan_chains(session, network="mainnet"),
                fetch_routescan_chains(session, network="testnet"),
                fetch_blockscout_chains(session),
                fetch_routescan_vanity_urls(session),
                return_exceptions=True,
            ),
            asyncio.gather(
                fetch_blockscout_api_chain_ids(session),
                fetch_blockscout_plan_restrictions(session),
                return_exceptions=True,
            ),
        )
        etherscan_chains = _report("chains from Etherscan", etherscan) or []
        routescan_main_chains = _report("chains from Routescan (mainnet)", routescan_main) or []
        routescan_test_chains = _report("chains from Routescan (testnet)", routescan_test) or []
        blockscout_chains = _report("chains from Blockscout", blockscout)
        blockscout_api_ids = _report("chains on Blockscout's API (api.blockscout.com)", blockscout_api)
        plan_restrictions = _report("Blockscout chains that need a paid plan", blockscout_plans)
        vanity_map = _report("Routescan vanity hostnames", vanity) or {}

        # ------------------------------------------------------------------
        # 2. Route Blockscout's own chains through api.blockscout.com
        # ------------------------------------------------------------------
        if blockscout_chains is not None:
            if blockscout_api_ids is None:
                # Without the list, Blockscout's own chains would keep their
                # per-chain API URLs, which no longer work.
                print("  ✗ Skipping Blockscout chains: Blockscout's API chain list is unavailable")
                blockscout_chains = None
            else:
                unmatched = apply_blockscout_api(blockscout_chains, blockscout_api_ids)
                routed = len(blockscout_api_ids) - len(unmatched)
                print(f"  ✓ Routed {routed} Blockscout chains through api.blockscout.com")
                if unmatched:
                    print(f"  ⚠ No Blockscout-hosted explorer for these API chains: {sorted(unmatched)}")
                # Without plan data, clients still learn a chain's restriction
                # from its first HTTP 402, so a failed fetch is not fatal.
                if plan_restrictions is not None:
                    unmatched = apply_blockscout_plans(blockscout_chains, plan_restrictions)
                    print(f"  ✓ Marked {len(plan_restrictions) - len(unmatched)} Blockscout chains as paid-plan only")
                    if unmatched:
                        print(f"  ⚠ No Blockscout API explorer for these paid-plan chains: {sorted(unmatched)}")

        # ------------------------------------------------------------------
        # 3. Merge
        # ------------------------------------------------------------------
        chain_sources = [etherscan_chains, routescan_main_chains, routescan_test_chains, blockscout_chains or []]
        merged = merge_chain_entries(chain_sources)
        print(f"  ✓ Merged: {len(merged)} unique chains")

        # ------------------------------------------------------------------
        # 4. Apply Routescan vanity hostnames
        # ------------------------------------------------------------------
        applied = 0
        for entry in merged:
            vanity_url = vanity_map.get(entry.chain_id)
            if vanity_url:
                for exp in entry.explorers:
                    if exp.type == "routescan":
                        exp.frontend_url_vanity = vanity_url
                        applied += 1
        print(f"  ✓ Applied vanity hostnames to {applied} explorers")

        # ------------------------------------------------------------------
        # 5. Write chains.json
        # ------------------------------------------------------------------
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        # merge_chain_entries() already returns entries sorted by chain ID.
        serialized = [entry.model_dump(mode="json") for entry in merged]
        CHAINS_JSON.write_text(
            json.dumps(serialized, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"  ✓ Written to {CHAINS_JSON}")

        # ------------------------------------------------------------------
        # 6. Write SUPPORTED_CHAINS.md
        # ------------------------------------------------------------------
        md_path = _PROJECT_ROOT / "SUPPORTED_CHAINS.md"
        lines = [
            "# Supported Chains",
            "",
            "Auto-generated by `uv run -m blockparty.registry.generate`.",
            "",
            "In the Blockscout column, **key** marks chains served through Blockscout's own API",
            "(`api.blockscout.com`), which requires an API key, and **paid** marks those that also",
            "need a paid Blockscout plan. The other Blockscout explorers are hosted independently and",
            "need no key.",
            "",
            "| Chain ID | Name | Testnet | Etherscan | Routescan | Blockscout |",
            "|----------|------|---------|-----------|-----------|------------|",
        ]
        for entry in merged:
            types = {e.type for e in entry.explorers}
            api_explorers = [e for e in entry.explorers if e.type == "blockscout" and e.requires_api_key]
            if any(e.plans_allowed for e in api_explorers):
                blockscout_mark = "✓ key, paid"
            elif api_explorers:
                blockscout_mark = "✓ key"
            else:
                blockscout_mark = "✓" if "blockscout" in types else ""
            lines.append(
                f"| {entry.chain_id} | {entry.name} | "
                f"{'✓' if entry.is_testnet else ''} | "
                f"{'✓' if 'etherscan' in types else ''} | "
                f"{'✓' if 'routescan' in types else ''} | "
                f"{blockscout_mark} |"
            )
        lines.append("")
        md_path.write_text("\n".join(lines), encoding="utf-8")
        print(f"  ✓ Written to {md_path}")


def main() -> None:
    asyncio.run(_generate())


if __name__ == "__main__":
    main()
