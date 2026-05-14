"""M-gate market_state.compute_market_state + snapshot_for."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from canslim._typing_helpers import to_date
from canslim.strategy.market_state import (
    DD_DROP_THRESHOLD,
    compute_market_state,
    snapshot_for,
)

_DD_BAR_INDEX = 150


def _synthetic_spy(n_calendar: int = 300, base: float = 400.0) -> pl.DataFrame:
    """SPY-like rising series with a single distribution day at _DD_BAR_INDEX."""
    start = date(2018, 1, 2)
    rows: list[dict[str, object]] = []
    price = base
    for i in range(n_calendar):
        d = start + timedelta(days=i)
        # Skip weekends to mimic a trading calendar (cheap approximation).
        if d.weekday() >= 5:
            continue
        # At trading-row index _DD_BAR_INDEX: distribution-day candle.
        if len(rows) == _DD_BAR_INDEX:
            close = price * (1 - 0.005)
            volume = 200_000_000
        else:
            close = price * (1 + 0.001)
            volume = 100_000_000
        rows.append(
            {
                "bar_date": d,
                "open": price,
                "high": close * 1.001,
                "low": close * 0.999,
                "close": close,
                "volume": volume,
                "trade_count": 1_000_000,
                "vwap": close,
            }
        )
        price = close
    return pl.DataFrame(rows)


def test_market_state_adds_sma_dd_columns() -> None:
    spy = _synthetic_spy()
    out = compute_market_state(spy)
    assert "sma200" in out.columns
    assert "dd_flag" in out.columns
    assert "dd_count_25d" in out.columns
    assert "allow_new_entries" in out.columns


def test_distribution_day_flagged_on_designed_bar() -> None:
    spy = _synthetic_spy()
    out = compute_market_state(spy)
    dd_flags = out["dd_flag"].to_list()
    assert dd_flags[_DD_BAR_INDEX] is True


def test_snapshot_returns_none_for_missing_date() -> None:
    spy = _synthetic_spy()
    out = compute_market_state(spy)
    snap = snapshot_for(out, date(1999, 1, 1))
    assert snap is None


def test_snapshot_allows_entries_when_above_sma_and_low_dd() -> None:
    spy = _synthetic_spy(n_calendar=400)
    out = compute_market_state(spy)
    # Final bar should be far above the rising 200-SMA and have low DD count.
    last = to_date(out["bar_date"].max())
    snap = snapshot_for(out, last)
    assert snap is not None
    assert snap.above_sma200 is True


def test_dd_drop_threshold_constant_is_positive() -> None:
    # Sanity: the canon-aligned default must remain a small positive number.
    assert 0.0 < DD_DROP_THRESHOLD < 0.01
