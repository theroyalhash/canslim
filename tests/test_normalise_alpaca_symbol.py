"""Tests for `normalise_alpaca_symbol` (issue #8 / Bug 11).

Alpaca tags delisted assets with a `_DELISTED` (or `_DEFUNCT` / `_SUSPENDED`)
suffix on the original symbol. The data API and FMP /profile both refuse the
tagged form. We strip the suffix in `list_assets` so the rest of the system
operates on clean symbols.
"""

from __future__ import annotations

import pytest

from canslim.data.alpaca_client import normalise_alpaca_symbol


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("AET_DELISTED", "AET"),
        ("SODA_DELISTED", "SODA"),
        ("AFSI_DELISTED", "AFSI"),
        ("VEAC_DELISTED", "VEAC"),
        ("ABCD_DEFUNCT", "ABCD"),
        ("ABCD_SUSPENDED", "ABCD"),
        # Idempotent on clean symbols.
        ("AAPL", "AAPL"),
        ("BRK.B", "BRK.B"),
        ("BAC-PA", "BAC-PA"),
        # Empty / falsy passes through unchanged.
        ("", ""),
    ],
)
def test_normalise_alpaca_symbol(raw: str, expected: str) -> None:
    assert normalise_alpaca_symbol(raw) == expected


def test_idempotent() -> None:
    once = normalise_alpaca_symbol("AET_DELISTED")
    twice = normalise_alpaca_symbol(once)
    assert once == twice == "AET"


def test_only_trailing_tag_is_stripped() -> None:
    # _DELISTED in the middle is not stripped; we only handle the trailing tag.
    assert normalise_alpaca_symbol("FOO_DELISTED_BAR") == "FOO_DELISTED_BAR"
