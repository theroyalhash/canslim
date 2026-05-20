"""Runtime PIT universe filter (Issue #44 Gap 2).

Pluggable ``(symbol, bar_date) -> bool`` predicate evaluated by
``engine_scan.scan_candidates`` after the alive-dates check. Closed
over a one-shot ``universe.parquet`` snapshot for O(1) lookup per
call. PIT semantics: ``ipo_date`` is compared against ``bar_date`` so
a young listing fails on early bars and starts passing only once it
clears ``require_ipo_age_days`` calendar days.

Static columns (market cap, sector, IPO date, ETF / ADR flags) live
on ``universe.parquet``; bar-relative gates (price floor, dollar
volume) are deliberately NOT computed here. The original brief left
them out because they would require a bars-cache handle inside the
closure, which couples the filter to a wider surface than it needs.
A future variant that wants those gates can compose:

    base_fn = make_filter(...)
    composed = lambda s, d: base_fn(s, d) and bar_gate(s, d, bundles)

\u2014 keeping the filter pure here and easy to unit-test.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

UniverseFilterFn = Callable[[str, date], bool]
"""Predicate evaluated by ``scan_candidates`` once per (symbol, bar)."""


@dataclass(slots=True)
class _UniverseSnapshot:
    """Lazily-loaded ``universe.parquet`` snapshot.

    Public API is :py:meth:`load`; instances are immutable and shared
    by closure with the filter function so the filter survives engine
    state resets.
    """

    df: pl.DataFrame

    @classmethod
    def load(cls, cache_dir: Path) -> _UniverseSnapshot:
        path = cache_dir / "universe" / "universe.parquet"
        if not path.exists():
            raise FileNotFoundError(
                f"universe.parquet not found at {path}; " "run scripts/build_universe.py first."
            )
        return cls(df=pl.read_parquet(path))


def make_filter(
    cache_dir: Path,
    *,
    min_market_cap: float | None = None,
    max_market_cap: float | None = None,
    exclude_sectors: list[str] | None = None,
    require_ipo_age_days: int | None = None,
) -> UniverseFilterFn:
    """Build a PIT filter function closing over a cached snapshot.

    All thresholds default to ``None`` = no constraint. The returned
    fn short-circuits on the cheap symbol-membership check first.
    Symbols absent from the snapshot return ``False`` \u2014 the filter
    only ever vouches for rows it has read.
    """
    snap = _UniverseSnapshot.load(cache_dir)
    static_idx: dict[str, dict[str, Any]] = {str(row["symbol"]): row for row in snap.df.to_dicts()}
    excluded = set(exclude_sectors) if exclude_sectors else set()

    def _fn(symbol: str, bar_date: date) -> bool:  # noqa: PLR0911 — cascade of cheap predicates
        row = static_idx.get(symbol)
        if row is None:
            return False
        if min_market_cap is not None:
            mc = row.get("market_cap")
            if mc is None or float(mc) < min_market_cap:
                return False
        if max_market_cap is not None:
            mc = row.get("market_cap")
            if mc is None or float(mc) > max_market_cap:
                return False
        if excluded:
            sector = row.get("sector")
            if sector in excluded:
                return False
        if require_ipo_age_days is not None:
            ipo = row.get("ipo_date")
            if ipo is None:
                return False
            if (bar_date - ipo).days < require_ipo_age_days:
                return False
        return True

    return _fn


__all__ = ["UniverseFilterFn", "make_filter"]
