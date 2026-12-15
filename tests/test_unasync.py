"""The sync client and pool are generated from their async sources."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_TOOL = Path(__file__).resolve().parents[1] / "tools" / "unasync.py"


@pytest.fixture(scope="module")
def unasync():
    spec = importlib.util.spec_from_file_location("unasync", _TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_generated_sync_modules_are_current(unasync):
    for src, dst in unasync.FILES.items():
        expected = unasync.ruff_normalize(unasync.unasync(src.read_text(encoding="utf-8"), src.name), dst)
        assert dst.read_text(encoding="utf-8") == expected, (
            f"{dst.name} is stale; edit {src.name} and run `uv run tools/unasync.py`"
        )
