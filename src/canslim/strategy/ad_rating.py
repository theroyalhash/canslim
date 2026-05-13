"""Accumulation/Distribution rating over the trailing 50 bars.

IBD's classic A/D ratio (canon `i_gate.i1_ad_*`):

    up_vol   = sum(volume where close > prior_close) over `ad_window` bars
    down_vol = sum(volume where close < prior_close) over `ad_window` bars
    ad_ratio = up_vol / down_vol   if down_vol > 0 else +inf (if up_vol > 0)

The I-gate passes when `ad_ratio >= i1_ad_min_ratio` (canon default 1.25,
IBD rating B). Letter grades from `i1_rating_thresholds` are exposed but
the gate uses the numeric threshold directly.

Pure function over an in-memory OHLCV frame. The engine pre-computes the
rolling ratio as a polars column so per-symbol look-ups at bar_date are
O(1).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import polars as pl

# Defaults mirror canon at PR13 time; engine passes explicit canon values.
AD_WINDOW = 50  # canon i_gate.i1_ad_window_days
AD_MIN_RATIO = 1.25  # canon i_gate.i1_ad_min_ratio


@dataclass(frozen=True, slots=True)
class ADSnapshot:
    """A/D state for a single (symbol, bar_date)."""

    bar_date: date
    up_volume: int | None
    down_volume: int | None
    ad_ratio: float | None  # up / down; +inf if down=0 and up>0; None if both 0
    passes_min: bool  # ad_ratio >= min_ratio (canon i1_ad_min_ratio)


def compute_ad_series(
    bars: pl.DataFrame,
    *,
    ad_window: int = AD_WINDOW,
    min_ratio: float = AD_MIN_RATIO,
) -> pl.DataFrame:
    """Return `bars` augmented with rolling up/down volume + IBD A/D ratio.

    Input columns required: `bar_date`, `close`, `volume`. The output adds:
      - `up_volume`: rolling sum of volume on up days
      - `down_volume`: rolling sum of volume on down days
      - `ad_ratio`: up_volume / down_volume; None when down=0 and up=0;
        a large finite number (10.0) when down=0 and up>0 (sentinel "max
        bullish" so downstream comparisons stay finite without inf math)
      - `passes_min`: ad_ratio >= min_ratio (canon i1_ad_min_ratio)
    """
    if bars.is_empty():
        return bars

    out = bars.sort("bar_date").with_columns(
        pl.col("close").shift(1).alias("_prev_close"),
    )
    out = out.with_columns(
        pl.when(pl.col("close") > pl.col("_prev_close"))
        .then(pl.col("volume"))
        .otherwise(0)
        .alias("_up_vol"),
        pl.when(pl.col("close") < pl.col("_prev_close"))
        .then(pl.col("volume"))
        .otherwise(0)
        .alias("_down_vol"),
    )
    out = out.with_columns(
        pl.col("_up_vol")
        .rolling_sum(window_size=ad_window, min_periods=ad_window)
        .alias("up_volume"),
        pl.col("_down_vol")
        .rolling_sum(window_size=ad_window, min_periods=ad_window)
        .alias("down_volume"),
    )
    # ratio = up/down with sensible fallbacks. Sentinel 10.0 represents
    # "down=0 and up>0" — a finite stand-in for +inf that keeps polars math
    # simple. The numeric threshold (canon 1.25) is far below 10.0 so any
    # passes_min comparison classifies correctly.
    out = out.with_columns(
        pl.when(pl.col("down_volume") > 0)
        .then(pl.col("up_volume") / pl.col("down_volume"))
        .otherwise(
            pl.when(pl.col("up_volume") > 0).then(10.0).otherwise(None),
        )
        .alias("ad_ratio"),
    )
    out = out.with_columns(
        (pl.col("ad_ratio") >= min_ratio).fill_null(value=False).alias("passes_min"),
    )
    return out.drop(["_prev_close", "_up_vol", "_down_vol"])


def snapshot_for(series: pl.DataFrame, bar_date: date) -> ADSnapshot | None:
    """Pluck the A/D snapshot for `bar_date` from a precomputed series.

    Returns None when `bar_date` is not present (weekend, holiday, or
    symbol not yet trading).
    """
    row = series.filter(pl.col("bar_date") == bar_date)
    if row.is_empty():
        return None
    r = row.row(0, named=True)
    ratio = r["ad_ratio"]
    up = r["up_volume"]
    down = r["down_volume"]
    return ADSnapshot(
        bar_date=bar_date,
        up_volume=int(up) if up is not None else None,
        down_volume=int(down) if down is not None else None,
        ad_ratio=float(ratio) if ratio is not None else None,
        passes_min=bool(r["passes_min"]),
    )


__all__ = [
    "AD_MIN_RATIO",
    "AD_WINDOW",
    "ADSnapshot",
    "compute_ad_series",
    "snapshot_for",
]
