"""Frontend URL builders for explorer pages.

Constructs human-facing URLs for addresses, transactions, tokens, and blocks
across all three explorer providers.  Routescan URLs prefer vanity hostnames
when available, falling back to the generic pattern.

Usage::

    urls = ExplorerURLs(
        explorer_type="etherscan",
        frontend_url="https://basescan.org/",
    )
    print(urls.address("0x..."))  # https://basescan.org/address/0x...
    print(urls.tx("0x..."))       # https://basescan.org/tx/0x...
"""

from __future__ import annotations

from blockparty._types import ExplorerType


class ExplorerURLs:
    """Build frontend explorer URLs for a specific chain and provider.

    Args:
        explorer_type: The explorer provider.
        frontend_url: The base frontend URL (always present).
        frontend_url_vanity: Vanity hostname URL (Routescan only).
        chain_id: The chain ID (needed for Routescan generic URLs).
        is_testnet: Whether this is a testnet chain.
    """

    __slots__ = (
        "_type",
        "_base",
        "_vanity",
        "_chain_id",
        "_is_testnet",
    )

    def __init__(
        self,
        explorer_type: ExplorerType,
        frontend_url: str,
        frontend_url_vanity: str | None = None,
        chain_id: int | None = None,
        is_testnet: bool = False,
    ) -> None:
        self._type = explorer_type
        self._base = frontend_url.rstrip("/")
        self._vanity = frontend_url_vanity.rstrip("/") if frontend_url_vanity else None
        self._chain_id = chain_id
        self._is_testnet = is_testnet

    def _url(self, path: str, *, needs_chainid: bool = False) -> str:
        """Build a frontend URL for *path* on this explorer.

        Routescan prefers the vanity hostname when available.  On the generic
        ``routescan.io`` host, ``chainid`` is always appended; on vanity hosts
        it is only appended when *needs_chainid* is set (``/block/`` pages,
        per Routescan docs).
        """
        if self._type != "routescan":
            return f"{self._base}{path}"

        if self._vanity:
            url = f"{self._vanity}{path}"
            if not needs_chainid:
                return url
        else:
            base = "https://testnet.routescan.io" if self._is_testnet else "https://routescan.io"
            url = f"{base}{path}"
        return url if self._chain_id is None else f"{url}?chainid={self._chain_id}"

    def address(self, address: str) -> str:
        """URL for an address page."""
        return self._url(f"/address/{address}")

    def tx(self, tx_hash: str) -> str:
        """URL for a transaction page."""
        return self._url(f"/tx/{tx_hash}")

    def token(self, token_address: str) -> str:
        """URL for a token page."""
        return self._url(f"/token/{token_address}")

    def block(self, block_number: int) -> str:
        """URL for a block page.

        Note: Routescan ``/block/`` always requires ``chainid`` even on vanity hosts.
        """
        return self._url(f"/block/{block_number}", needs_chainid=True)

    def blocks(self) -> str:
        """URL for the blocks listing page."""
        return self._url("/blocks")

    def __repr__(self) -> str:
        return f"ExplorerURLs(type={self._type!r}, base={self._base!r})"
