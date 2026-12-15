"""Blockscout backend.

Blockscout exposes an Etherscan-compatible API at ``{base}/api``.  Chains
that Blockscout hosts itself are served through its own API at
``https://api.blockscout.com/{chain_id}/api``, which requires an API key.
Independently hosted instances use their own hostnames (e.g.
``https://explorer.example.org/api``) and are never sent a key.  The chain
registry records which is which (``ExplorerInfo.requires_api_key``).

Key differences from Etherscan/Routescan:
- ``transactionHash`` instead of ``hash``
- ``callType`` instead of ``type`` (though ``type`` is also often present)
- No top-level ``status`` field in responses
- Rate limit info via ``X-Ratelimit-*`` response headers
- ``index`` field present (not ``traceId``)
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from blockparty._types import ExplorerType
from blockparty.backends._base import ExplorerBackendBase
from blockparty.backends._errors import classify_error
from blockparty.exceptions import (
    ChainNotSupportedError,
    ExplorerAPIError,
    InvalidAPIKeyError,
    RateLimitError,
)

if TYPE_CHECKING:
    from blockparty.client._transport import TransportHTTPError

# Body of the HTTP 402 Blockscout's API returns for a chain the plan can't use:
# {"error":"Featured chain 8453 requires one of the following plans: Builder, Business, Pro",...}
_PLAN_RESTRICTED_CHAIN = re.compile(r"Featured chain \d+ requires one of the following plans:[^\"]*")


class BlockscoutBackend(ExplorerBackendBase):
    """Blockscout explorer backend.

    Inherits shared param building from :class:`ExplorerBackendBase` but
    overrides normalization (field remapping) and error parsing (Blockscout
    does not use the ``status=0`` convention).
    """

    @property
    def name(self) -> ExplorerType:
        return "blockscout"

    def normalize_internal_tx(self, raw: dict[str, Any]) -> dict[str, Any]:
        """Remap Blockscout-specific field names to the canonical schema.

        - ``transactionHash`` → ``hash`` (if ``hash`` not already present)
        - ``callType`` → ``type`` (if ``type`` not already present)
        """
        normalized = dict(raw)

        if "transactionHash" in normalized and "hash" not in normalized:
            normalized["hash"] = normalized.pop("transactionHash")

        if "callType" in normalized and "type" not in normalized:
            normalized["type"] = normalized["callType"]

        return normalized

    def parse_error(self, response_data: dict[str, Any]) -> ExplorerAPIError | None:
        """Parse errors from Blockscout responses.

        Blockscout does not use a top-level ``status`` field.  Instead,
        success is indicated by ``message="OK"`` or ``result`` being a
        list.  Everything else is treated as an error and classified via
        :func:`~blockparty.backends._errors.classify_error`.
        """
        message = response_data.get("message", "")
        result = response_data.get("result", "")

        # Success conditions.
        if message == "OK" or isinstance(result, list):
            return None

        result_str = result if isinstance(result, str) else None

        # Only treat as error if message is clearly an error indicator.
        if message and message != "OK":
            return classify_error(message, result_str)

        return None

    def classify_http_error(self, error: TransportHTTPError) -> Exception:
        """Classify HTTP errors from Blockscout's API.

        Blockscout's API reports errors as an HTTP status with a JSON body
        like ``{"error": "Unauthorized"}``:

        - 402 for a chain the plan can't use →
          :class:`~blockparty.exceptions.ChainNotSupportedError`
        - 401 (bad key), or 402 asking for an API key →
          :class:`~blockparty.exceptions.InvalidAPIKeyError`
        - 429 → :class:`~blockparty.exceptions.RateLimitError`

        Anything else (including other 402s, such as an endpoint the plan
        doesn't include) is returned unchanged.
        """
        status, text = error.status_code, _error_text(error.body)
        classified: ExplorerAPIError
        if status == 402 and (match := _PLAN_RESTRICTED_CHAIN.search(error.body)):
            classified = ChainNotSupportedError(match.group(0))
        elif status == 401 or (status == 402 and "api key" in text.lower()):
            classified = InvalidAPIKeyError(f"HTTP {status}: {text or 'Unauthorized'}")
        elif status == 429:
            classified = RateLimitError(f"HTTP 429: {text or 'Too Many Requests'}")
        else:
            return error
        classified.__cause__ = error
        return classified


def _error_text(body: str) -> str:
    """The message in a JSON error body (``{"error": "..."}``), or the body itself."""
    try:
        data = json.loads(body)
    except ValueError:  # not JSON, or cut off by TransportHTTPError's 200-character limit
        return body.strip()
    if isinstance(data, dict) and isinstance(data.get("error"), str):
        return str(data["error"])
    return body.strip()
