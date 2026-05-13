"""IBD-style Relative Strength rating.

Formula (canon `l_gate.l1_weights`):
    weighted_return = w3m * R(3m) + w6m * R(6m) + w9m * R(9m) + w12m * R(12m)
where R(N) = close(today) / close(today - N trading days) - 1.

Canon defaults at PR13: w3m=2, w6m=1, w9m=1, w12m=1 (raw weights, not
normalised). The cross-sectional percentile rank produces an integer
1..99 RS rating. The L-gate uses two thresholds:
  - `l1_rs_universe_threshold` (80) for universe inclusion
  - `l1_rs_entry_threshold` (85) for entry trigger

Computed weekly, not daily, because crossing 4916 symbols every bar is
expensive and the rank only meaningfully changes on the order of weeks.
The engine caches the last RS table and reuses it Mon..Fri until the
next weekly recompute (Friday close).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

import polars as pl

# Trading-day offsets (252 trading days per year, ~21 per month).
TD_3M = 63
TD_6M = 126
TD_9M = 189
TD_12M = 252

# Canon defaults at PR13 (l_gate.l1_weights). Callers pass explicit
# weights from CanonView in the engine path; module-level constants are
# only used by unit tests that exercise the math in isolation.
WEIGHT_3M = 2.0
WEIGHT_6M = 1.0
WEIGHT_9M = 1.0
WEIGHT_12M = 1.0

RS_UNIVERSE_THRESHOLD = 80  # canon l1_rs_universe_threshold
RS_ENTRY_THRESHOLD = 85  # canon l1_rs_entry_threshold


@dataclass(frozen=True, slots=True)
class RSTable:
    """One cross-section of RS ratings keyed by symbol."""

    bar_date: date
    rs_by_symbol: Mapping[str, int]

    def rating(self, symbol: str) -> int | None:
        return self.rs_by_symbol.get(symbol.upper())

    def passes(self, symbol: str, *, threshold: int = RS_ENTRY_THRESHOLD) -> bool:
        rs = self.rating(symbol)
        return rs is not None and rs >= threshold


def _weighted_return(
    close_now: float,
    lookbacks: Mapping[int, float | None],
    *,
    w3m: float = WEIGHT_3M,
    w6m: float = WEIGHT_6M,
    w9m: float = WEIGHT_9M,
    w12m: float = WEIGHT_12M,
) -> float | None:
    """Compute the IBD weighted return given close prices at the lookback offsets.

    `lookbacks` maps each TD offset (63/126/189/252) -> close price at that
    offset, or None if insufficient history. Returns None if any of the four
    lookbacks is None.
    """
    c3, c6, c9, c12 = (
        lookbacks.get(TD_3M),
        lookbacks.get(TD_6M),
        lookbacks.get(TD_9M),
        lookbacks.get(TD_12M),
    )
    if c3 is None or c6 is None or c9 is None or c12 is None:
        return None
    if c3 <= 0 or c6 <= 0 or c9 <= 0 or c12 <= 0:
        return None
    r3 = close_now / c3 - 1.0
    r6 = close_now / c6 - 1.0
    r9 = close_now / c9 - 1.0
    r12 = close_now / c12 - 1.0
    return w3m * r3 + w6m * r6 + w9m * r9 + w12m * r12


def compute_rs_table(
    closes_by_symbol: Mapping[str, pl.DataFrame],
    bar_date: date,
    *,
    w3m: float = WEIGHT_3M,
    w6m: float = WEIGHT_6M,
    w9m: float = WEIGHT_9M,
    w12m: float = WEIGHT_12M,
) -> RSTable:
    """Compute the cross-sectional RS rating table for `bar_date`.

    `closes_by_symbol` maps symbol -> bars frame with `bar_date` and `close`
    columns (sorted ascending). Only symbols with sufficient history (12m
    lookback available) contribute to the universe percentile rank.
    """
    weighted: dict[str, float] = {}
    for sym, bars in closes_by_symbol.items():
        if bars.is_empty():
            continue
        eligible = bars.filter(pl.col("bar_date") <= bar_date)
        if eligible.height < TD_12M + 1:
            continue
        # Latest close on or before bar_date (tail) and lookback closes.
        closes = eligible["close"].to_list()
        dates = eligible["bar_date"].to_list()
        if dates[-1] != bar_date:
            # The latest bar is from before bar_date (symbol not trading
            # that day). Skip rather than approximate.
            continue
        close_now = closes[-1]
        if close_now is None or close_now <= 0:
            continue
        # Negative index offsets: closes[-1] is `bar_date`; closes[-1-N] is N days back.
        lookbacks: dict[int, float | None] = {}
        for td in (TD_3M, TD_6M, TD_9M, TD_12M):
            idx = -1 - td
            if -idx > len(closes):
                lookbacks[td] = None
            else:
                lookbacks[td] = closes[idx]
        wr = _weighted_return(close_now, lookbacks, w3m=w3m, w6m=w6m, w9m=w9m, w12m=w12m)
        if wr is not None:
            weighted[sym.upper()] = wr

    if not weighted:
        return RSTable(bar_date=bar_date, rs_by_symbol={})

    # Cross-sectional percentile rank -> integer 1..99.
    items = sorted(weighted.items(), key=lambda kv: kv[1])
    n = len(items)
    rs_by_symbol: dict[str, int] = {}
    for i, (sym, _) in enumerate(items):
        # Rank percentile: (i / (n - 1)) * 99 + 1, then floor + clamp.
        pct = (i / max(1, n - 1)) * 99.0 + 1.0
        rs_by_symbol[sym] = max(1, min(99, int(pct)))
    return RSTable(bar_date=bar_date, rs_by_symbol=rs_by_symbol)


WEEKLY_RECOMPUTE_WEEKDAY = 4  # Friday


def should_recompute(last_rs_date: date | None, bar_date: date) -> bool:
    """Return True when the engine should recompute the RS table.

    Recompute on the first call (no prior date), on Fridays, or when the
    last RS table is more than 7 calendar days stale.
    """
    if last_rs_date is None:
        return True
    if bar_date.weekday() == WEEKLY_RECOMPUTE_WEEKDAY:
        return True
    return (bar_date - last_rs_date) >= timedelta(days=7)


__all__ = [
    "RS_ENTRY_THRESHOLD",
    "RS_UNIVERSE_THRESHOLD",
    "TD_3M",
    "TD_6M",
    "TD_9M",
    "TD_12M",
    "WEIGHT_3M",
    "WEIGHT_6M",
    "WEIGHT_9M",
    "WEIGHT_12M",
    "RSTable",
    "compute_rs_table",
    "should_recompute",
]
