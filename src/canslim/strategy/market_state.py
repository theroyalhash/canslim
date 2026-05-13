"""M-gate: market state from SPY (200-SMA + Distribution Day count).

Per the PR13 spec:

    M passes  iff  close >= SMA200(close) at bar_date
              AND  number of distribution days in the last 25 trading days <= 3

Distribution day (DD) definition:
    DD = day where close < prior close by at least 0.2%
         AND volume > prior day volume

A DD is identified on a day-by-day pass; the rolling count is just the sum
of DD flags over the last 25 trading days (inclusive of `bar_date`).

The M state is computed once per bar_date by the engine and applied as a
portfolio-level gate before any per-symbol C/A/S/L/I evaluation. Helpers
are pure functions over an in-memory SPY OHLCV frame so the engine can
pre-compute them as polars columns and look up via a date dict.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import polars as pl

# Defaults below mirror canon.yaml at PR13 time. The engine and tests
# should pass explicit values from `CanonView` so a future canon-change PR
# only touches the YAML — not these constants. The defaults stay only so
# unit tests can call helpers without wiring a CanonView.
DD_DROP_THRESHOLD = 0.002  # canon m_gate.m2_dd_min_drop
DD_WINDOW_TRADING_DAYS = 25  # canon m_gate.m2_dd_window_days
DD_MAX_FOR_M_PASS = 6  # canon m_gate.m2_dd_threshold (downtrend if DD >= 6)
SMA_PERIOD = 200  # canon m_gate.m1_spy_sma_period


@dataclass(frozen=True, slots=True)
class MarketSnapshot:
    """M-gate state for a single bar date."""

    bar_date: date
    spy_close: float
    spy_sma200: float | None
    above_sma200: bool
    dd_today: bool
    dd_count_25d: int
    allow_new_entries: bool


def compute_market_state(
    spy_bars: pl.DataFrame,
    *,
    sma_period: int = SMA_PERIOD,
    dd_drop_threshold: float = DD_DROP_THRESHOLD,
    dd_window: int = DD_WINDOW_TRADING_DAYS,
    dd_max_for_pass: int = DD_MAX_FOR_M_PASS,
) -> pl.DataFrame:
    """Return SPY frame augmented with `sma200`, `dd_flag`, `dd_count_25d`.

    Input columns required: `bar_date`, `close`, `volume`. Extra columns
    are preserved. Output columns added:
      - `sma200`: trailing `sma_period`-day mean of close
      - `dd_flag`: bool, today is a distribution day vs the prior bar
      - `dd_count_25d`: int, rolling sum of `dd_flag` over `dd_window` rows
      - `allow_new_entries`: close >= sma200 AND dd_count_25d < dd_max_for_pass

    The M-gate is "downtrend if DD count >= dd_max_for_pass" per canon
    m2_dd_threshold. We allow entries only while strictly below that count
    (i.e. `<` not `<=`) so the threshold itself is the disqualifying value.
    """
    if spy_bars.is_empty():
        return spy_bars

    out = spy_bars.sort("bar_date")
    out = out.with_columns(
        pl.col("close")
        .rolling_mean(window_size=sma_period, min_periods=sma_period)
        .alias("sma200"),
        pl.col("close").shift(1).alias("_prev_close"),
        pl.col("volume").shift(1).alias("_prev_volume"),
    )
    out = out.with_columns(
        ((pl.col("close") - pl.col("_prev_close")) / pl.col("_prev_close") <= -dd_drop_threshold)
        .and_(pl.col("volume") > pl.col("_prev_volume"))
        .fill_null(value=False)
        .alias("dd_flag"),
    )
    out = out.with_columns(
        pl.col("dd_flag")
        .cast(pl.Int32)
        .rolling_sum(window_size=dd_window, min_periods=1)
        .alias("dd_count_25d"),
    )
    out = out.with_columns(
        ((pl.col("close") >= pl.col("sma200")) & (pl.col("dd_count_25d") < dd_max_for_pass)).alias(
            "allow_new_entries"
        ),
    )
    return out.drop(["_prev_close", "_prev_volume"])


def snapshot_for(state: pl.DataFrame, bar_date: date) -> MarketSnapshot | None:
    """Pluck the M snapshot for `bar_date` from a precomputed state frame.

    Returns None when `bar_date` is not in the SPY history (weekend, holiday).
    """
    row = state.filter(pl.col("bar_date") == bar_date)
    if row.is_empty():
        return None
    r = row.row(0, named=True)
    sma = r["sma200"]
    return MarketSnapshot(
        bar_date=bar_date,
        spy_close=float(r["close"]),
        spy_sma200=float(sma) if sma is not None else None,
        above_sma200=bool(sma is not None and r["close"] >= sma),
        dd_today=bool(r["dd_flag"]),
        dd_count_25d=int(r["dd_count_25d"] or 0),
        allow_new_entries=bool(r["allow_new_entries"]),
    )


__all__ = [
    "DD_DROP_THRESHOLD",
    "DD_MAX_FOR_M_PASS",
    "DD_WINDOW_TRADING_DAYS",
    "SMA_PERIOD",
    "MarketSnapshot",
    "compute_market_state",
    "snapshot_for",
]
