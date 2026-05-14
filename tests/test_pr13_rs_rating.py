"""IBD weighted-return + cross-sectional percentile rank."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from canslim._typing_helpers import to_date
from canslim.strategy.rs_rating import (
    RS_ENTRY_THRESHOLD,
    TD_12M,
    compute_rs_table,
    should_recompute,
)


def _flat_series(symbol: str, n: int = 260, start_close: float = 100.0) -> pl.DataFrame:
    """Symbol with constant close = no weighted return."""
    start = date(2019, 1, 2)
    rows: list[dict[str, object]] = []
    d = start
    while len(rows) < n:
        if d.weekday() < 5:
            rows.append({"bar_date": d, "close": start_close})
        d += timedelta(days=1)
    return pl.DataFrame(rows)


def _rising_series(symbol: str, n: int = 260, slope: float = 0.001) -> pl.DataFrame:
    start = date(2019, 1, 2)
    rows: list[dict[str, object]] = []
    d = start
    price = 100.0
    while len(rows) < n:
        if d.weekday() < 5:
            rows.append({"bar_date": d, "close": price})
            price *= 1.0 + slope
        d += timedelta(days=1)
    return pl.DataFrame(rows)


def test_compute_rs_table_ranks_rising_above_flat() -> None:
    flat = _flat_series("FLAT")
    rising = _rising_series("FAST", slope=0.005)
    medium = _rising_series("MED", slope=0.001)
    closes = {"FLAT": flat, "FAST": rising, "MED": medium}
    last_date = to_date(flat["bar_date"].max())
    table = compute_rs_table(closes, last_date)
    fast_rs = table.rating("FAST")
    med_rs = table.rating("MED")
    flat_rs = table.rating("FLAT")
    assert fast_rs is not None
    assert med_rs is not None
    assert flat_rs is not None
    assert fast_rs > med_rs
    assert med_rs > flat_rs


def test_rs_table_skips_short_history() -> None:
    short = _rising_series("SHORT", n=TD_12M)  # not enough for the 12m lookback
    last_date = to_date(short["bar_date"].max())
    table = compute_rs_table({"SHORT": short}, last_date)
    assert table.rating("SHORT") is None


def test_should_recompute_on_first_call_and_fridays() -> None:
    friday = date(2024, 5, 17)  # Friday
    monday = date(2024, 5, 20)  # Monday
    assert should_recompute(None, monday) is True  # first ever
    assert should_recompute(monday, friday) is True  # next Friday
    assert should_recompute(monday, monday + timedelta(days=1)) is False  # mid-week


def test_passes_uses_entry_threshold_by_default() -> None:
    fast = _rising_series("FAST", slope=0.01)
    slow = _rising_series("SLOW", slope=0.0001)
    closes = {"FAST": fast, "SLOW": slow}
    last_date = to_date(fast["bar_date"].max())
    table = compute_rs_table(closes, last_date)
    # With only two symbols, FAST is at 99 (top) and SLOW at 1 (bottom).
    assert table.passes("FAST") is True
    assert table.passes("SLOW", threshold=RS_ENTRY_THRESHOLD) is False
