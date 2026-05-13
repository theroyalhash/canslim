"""Engine-side data preparation: universe-alive index + precomputed series.

The engine repeatedly asks two questions per bar:
  1. Which symbols are alive (have a bar) on `bar_date`?
  2. What are the precomputed indicator values (50d $vol, 50d avg shares,
     A/D series) for symbol X up to bar_date?

We answer (1) by indexing each symbol's bars parquet into a set of
dates. Answer (2) by extending the symbol's frame with rolling columns
once at engine init and slicing by bar_date at lookup time.

Memory budget: 4916 symbols x ~2500 bars x ~10 columns x 8 bytes = ~1 GB
worst case. Polars stores compactly; the engine pays this once and then
does O(1) lookups via `.filter`. If memory becomes an issue we can
lazy-load per symbol with an LRU cache — punted until run-time.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import polars as pl

from canslim._typing_helpers import to_float
from canslim.data.bars import load_bars
from canslim.strategy.ad_rating import compute_ad_series

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class SymbolBundle:
    """Per-symbol precomputed frame + date-index for fast lookups."""

    symbol: str
    bars: pl.DataFrame  # bars + ad columns + 50d vol/$vol rolling
    alive_dates: set[date]
    earliest: date
    latest: date


_UNIVERSE_ROLLUP_WINDOW = 50


def _attach_universe_rollups(frame: pl.DataFrame) -> pl.DataFrame:
    """Add `dollar_volume`, `dollar_volume_50d`, `avg_shares_50d` columns."""
    if frame.is_empty():
        return frame
    return frame.with_columns(
        (pl.col("close") * pl.col("volume").cast(pl.Float64)).alias("dollar_volume")
    ).with_columns(
        pl.col("dollar_volume")
        .rolling_mean(window_size=_UNIVERSE_ROLLUP_WINDOW, min_periods=_UNIVERSE_ROLLUP_WINDOW)
        .alias("dollar_volume_50d"),
        pl.col("volume")
        .cast(pl.Float64)
        .rolling_mean(window_size=_UNIVERSE_ROLLUP_WINDOW, min_periods=_UNIVERSE_ROLLUP_WINDOW)
        .alias("avg_shares_50d"),
    )


def prepare_symbol(
    cache_dir: Path,
    symbol: str,
    *,
    ad_window: int,
    ad_min_ratio: float,
) -> SymbolBundle | None:
    """Load bars + augment with A/D + universe rollups. None if no cache."""
    bars = load_bars(cache_dir, symbol)
    if bars.is_empty():
        return None
    augmented = _attach_universe_rollups(bars)
    augmented = compute_ad_series(augmented, ad_window=ad_window, min_ratio=ad_min_ratio)
    dates = augmented["bar_date"].to_list()
    return SymbolBundle(
        symbol=symbol.upper(),
        bars=augmented,
        alive_dates=set(dates),
        earliest=dates[0],
        latest=dates[-1],
    )


def slice_to_date(bundle: SymbolBundle, bar_date: date) -> pl.DataFrame:
    """PIT slice: rows with bar_date <= the requested date."""
    return bundle.bars.filter(pl.col("bar_date") <= bar_date)


def latest_row_at(bundle: SymbolBundle, bar_date: date) -> dict[str, object] | None:
    """Return the latest single row at `bar_date` as a dict (None if missing)."""
    if bar_date not in bundle.alive_dates:
        return None
    row = bundle.bars.filter(pl.col("bar_date") == bar_date)
    if row.is_empty():
        return None
    return row.row(0, named=True)


def passes_universe_numeric(
    *,
    bar_date: date,
    row: dict[str, object],
    min_price: float,
    min_dollar_volume_50d: float,
    min_avg_shares_50d: float,
) -> bool:
    """Cheap PIT universe filter using the latest bar's rolling stats.

    `min_market_cap_usd` is NOT applied here \u2014 we lack PIT mcap; the
    dollar-volume floor acts as a coarse proxy (a symbol trading $20M/day
    is virtually never sub-300M-mcap small-cap).
    """
    close = row.get("close")
    dollar_volume_50d = row.get("dollar_volume_50d")
    avg_shares_50d = row.get("avg_shares_50d")
    if close is None or dollar_volume_50d is None or avg_shares_50d is None:
        return False
    if to_float(close) < min_price:
        return False
    if to_float(dollar_volume_50d) < min_dollar_volume_50d:
        return False
    return to_float(avg_shares_50d) >= min_avg_shares_50d


def closes_by_symbol(
    bundles: dict[str, SymbolBundle],
) -> dict[str, pl.DataFrame]:
    """Project each bundle to just (bar_date, close) for RS computation."""
    return {sym: b.bars.select(["bar_date", "close"]) for sym, b in bundles.items()}


def alive_symbols_on(
    bundles: dict[str, SymbolBundle],
    bar_date: date,
) -> list[str]:
    """List symbols whose `alive_dates` includes `bar_date`. O(N)."""
    return [
        sym
        for sym, b in bundles.items()
        if b.earliest <= bar_date <= b.latest and bar_date in b.alive_dates
    ]


__all__ = [
    "SymbolBundle",
    "alive_symbols_on",
    "closes_by_symbol",
    "latest_row_at",
    "passes_universe_numeric",
    "prepare_symbol",
    "slice_to_date",
]
