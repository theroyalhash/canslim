"""Entry-candidate scan: cheap filters first, then expensive gate path.

Called once per bar by the engine. For each symbol alive on `bar_date`:

  1. Skip if already held or blacklisted.
  2. Apply cheap universe numeric filters (price, $vol, shares).
  3. Skip if RS < canon entry threshold (RS table is precomputed
     weekly, so this is a dict lookup).
  4. Detect a chart pattern; skip if none.
  5. Load PIT fundamentals + A/D snapshot.
  6. Run full C/A/N/S/L/I gates.

Returns the (symbol, pivot) list for positions that pass everything.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl

from canslim.backtest.data_prep import (
    SymbolBundle,
    latest_row_at,
    passes_universe_numeric,
    slice_to_date,
)
from canslim.data.fundamentals import as_of as fundamentals_as_of
from canslim.strategy.ad_rating import snapshot_for as ad_snapshot_for
from canslim.strategy.canon_view import CanonView
from canslim.strategy.gates import EntryContext, evaluate_all
from canslim.strategy.patterns import detect_any
from canslim.strategy.portfolio import Portfolio
from canslim.strategy.rs_rating import RSTable


def scan_candidates(
    *,
    bar_date: date,
    cache_dir: Path,
    canon: CanonView,
    portfolio: Portfolio,
    bundles: dict[str, SymbolBundle],
    rs_table: RSTable,
) -> list[tuple[str, float]]:
    """Run the gate pipeline and return (symbol, pivot) for entries."""
    out: list[tuple[str, float]] = []
    for sym, bundle in bundles.items():
        if bar_date not in bundle.alive_dates:
            continue
        if sym in portfolio.positions:
            continue
        if portfolio.is_blacklisted(sym, bar_date):
            continue
        row = latest_row_at(bundle, bar_date)
        if row is None:
            continue
        if not passes_universe_numeric(
            bar_date=bar_date,
            row=row,
            min_price=canon.universe.min_price_usd,
            min_dollar_volume_50d=canon.universe.min_avg_daily_dollar_volume_50d_usd,
            min_avg_shares_50d=canon.universe.min_avg_daily_shares_50d,
        ):
            continue
        rs = rs_table.rating(sym)
        if rs is None or rs < canon.l_.rs_entry_threshold:
            continue
        bars_sliced = slice_to_date(bundle, bar_date)
        pattern = detect_any(bars_sliced, bar_date=bar_date)
        if pattern is None:
            continue
        fundamentals = fundamentals_as_of(cache_dir, sym, bar_date=bar_date)
        ad_snap = ad_snapshot_for(bundle.bars, bar_date)
        ad_row = bundle.bars.filter(pl.col("bar_date") == bar_date)
        _ = ad_row  # kept for parity with engine pre-split; harmless
        ctx = EntryContext(
            symbol=sym,
            bar_date=bar_date,
            bars_to_date=bars_sliced,
            fundamentals=fundamentals,
            rs_table=rs_table,
            ad_snapshot=ad_snap,
            pattern=pattern,
            sector_top_ranked=None,
            cache_dir_for_fundamentals=cache_dir,
        )
        passed, _results = evaluate_all(ctx, canon)
        if passed:
            out.append((sym, pattern.pivot))
    return out


__all__ = [
    "scan_candidates",
]
