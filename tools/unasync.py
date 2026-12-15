"""Generate the sync client and pool from their async sources.

The async modules are the single source of truth; the sync modules are
derived from them by a fixed list of token rewrites (in the spirit of
`unasync <https://github.com/python-trio/unasync>`_).  Never edit the
generated files by hand — change the async source and re-run::

    uv run tools/unasync.py          # rewrite the sync modules
    uv run tools/unasync.py --check  # exit 1 if they are stale (used by tests)
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "blockparty"

FILES: dict[Path, Path] = {
    SRC / "client" / "async_client.py": SRC / "client" / "sync_client.py",
    SRC / "pool" / "async_pool.py": SRC / "pool" / "sync_pool.py",
}

# Ordered (pattern, replacement) rewrites.  Order matters where patterns overlap.
RULES: list[tuple[str, str]] = [
    # Library-specific session types and defaults.
    (r"aiohttp\.ClientSession", "requests.Session"),
    (r"httpx\.AsyncClient", "httpx.Client"),
    (r'"aiohttp"', '"requests"'),
    # Keywords and dunders.
    (r"\basync with\b", "with"),
    (r"\basync def\b", "def"),
    (r"\bawait ", ""),
    (r"__aenter__", "__enter__"),
    (r"__aexit__", "__exit__"),
    (r"\.acquire\(\)", ".acquire_sync()"),
    (r"\basyncio\.sleep\b", "time.sleep"),
    (r"(?m)^import asyncio$", "import time"),
    # Names: AsyncBlockpartyClient, LazyAsyncTransport, wrap_async_transport, async_client, ...
    (r"Async(?=[A-Z])", "Sync"),
    (r"\basync_", "sync_"),
    (r"_async_", "_sync_"),
    # Prose.
    (r"\bAsync\b", "Sync"),
]

HEADER = "# This file is generated from {source} by tools/unasync.py — do not edit.\n"


def unasync(source: str, source_name: str) -> str:
    """Apply the rewrite rules to *source* (pure text transform, no formatting)."""
    for pattern, replacement in RULES:
        source = re.sub(pattern, replacement, source)
    return HEADER.format(source=source_name) + source


def ruff_normalize(code: str, filename: Path) -> str:
    """Re-sort imports and re-format, since renames can change order and line lengths."""
    for args in (["check", "--select", "I", "--fix", "--exit-zero", "--quiet"], ["format", "--quiet"]):
        code = subprocess.run(
            [sys.executable, "-m", "ruff", *args, "--stdin-filename", str(filename), "-"],
            input=code,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    return code


def main(argv: list[str]) -> int:
    check = "--check" in argv
    stale: list[Path] = []
    for src, dst in FILES.items():
        generated = ruff_normalize(unasync(src.read_text(encoding="utf-8"), src.name), dst)
        if dst.exists() and dst.read_text(encoding="utf-8") == generated:
            continue
        stale.append(dst)
        if not check:
            dst.write_text(generated, encoding="utf-8")
    for path in stale:
        print(f"{'stale' if check else 'regenerated'}: {path.relative_to(SRC.parents[1])}")
    return 1 if check and stale else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
