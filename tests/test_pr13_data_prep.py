"""data_prep helpers: rollups, universe filters, alive lookup."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from canslim.backtest.data_prep import (
    SymbolBundle,
    alive_symbols_on,
    passes_universe_numeric,
)


def _bundle(symbol: str, dates: list[date], close: float = 100.0) -> SymbolBundle:
    bars = pl.DataFrame(
        {
            "bar_date": dates,
            "open": [close] * len(dates),
            "high": [close * 1.01] * len(dates),
            "low": [close * 0.99] * len(dates),
            "close": [close] * len(dates),
            "volume": [1_000_000] * len(dates),
            "trade_count": [100] * len(dates),
            "vwap": [close] * len(dates),
        }
    )
    return SymbolBundle(
        symbol=symbol,
        bars=bars,
        alive_dates=set(dates),
        earliest=dates[0],
        latest=dates[-1],
    )


def test_passes_universe_numeric_filters_short_history() -> None:
    row: dict[str, object] = {
        "close": 5.0,
        "dollar_volume_50d": 10_000_000.0,
        "avg_shares_50d": 100_000.0,
    }
    assert (
        passes_universe_numeric(
            bar_date=date(2024, 1, 2),
            row=row,
            min_price=10.0,
            min_dollar_volume_50d=20_000_000.0,
            min_avg_shares_50d=400_000.0,
        )
        is False
    )


def test_passes_universe_numeric_accepts_above_thresholds() -> None:
    row: dict[str, object] = {
        "close": 50.0,
        "dollar_volume_50d": 50_000_000.0,
        "avg_shares_50d": 1_000_000.0,
    }
    assert (
        passes_universe_numeric(
            bar_date=date(2024, 1, 2),
            row=row,
            min_price=10.0,
            min_dollar_volume_50d=20_000_000.0,
            min_avg_shares_50d=400_000.0,
        )
        is True
    )


def test_alive_symbols_on_filters_by_date_set() -> None:
    monday = date(2024, 6, 3)
    bundles = {
        "AAA": _bundle("AAA", [monday, monday + timedelta(days=1)]),
        "BBB": _bundle("BBB", [monday + timedelta(days=1)]),
    }
    alive = alive_symbols_on(bundles, monday)
    assert "AAA" in alive
    assert "BBB" not in alive
