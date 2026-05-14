"""A/D ratio computation over rolling volume up/down splits."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from canslim._typing_helpers import to_date
from canslim.strategy.ad_rating import compute_ad_series, snapshot_for


def _ohlcv(n: int = 80, up_streak_volume: int = 1_000_000) -> pl.DataFrame:
    """Series that rises every day on big volume = pure accumulation."""
    start = date(2020, 1, 2)
    rows: list[dict[str, object]] = []
    d = start
    close = 100.0
    while len(rows) < n:
        if d.weekday() < 5:
            rows.append(
                {
                    "bar_date": d,
                    "open": close,
                    "high": close * 1.01,
                    "low": close * 0.99,
                    "close": close * 1.01,
                    "volume": up_streak_volume,
                    "trade_count": 100,
                    "vwap": close,
                }
            )
            close *= 1.01
        d += timedelta(days=1)
    return pl.DataFrame(rows)


def test_ad_series_marks_pure_accumulation_passing() -> None:
    bars = _ohlcv()
    out = compute_ad_series(bars, ad_window=50, min_ratio=1.25)
    last = to_date(out["bar_date"].max())
    snap = snapshot_for(out, last)
    assert snap is not None
    # Pure rising series -> down_volume=0 -> sentinel +10.0 ratio.
    assert snap.ad_ratio is not None
    assert snap.ad_ratio >= 1.25
    assert snap.passes_min is True


def test_ad_series_short_history_returns_none_columns() -> None:
    bars = _ohlcv(n=10)
    out = compute_ad_series(bars, ad_window=50, min_ratio=1.25)
    last = to_date(out["bar_date"].max())
    snap = snapshot_for(out, last)
    # With <50 bars in the rolling window the snapshot is "not enough".
    assert snap is not None
    assert snap.passes_min is False
