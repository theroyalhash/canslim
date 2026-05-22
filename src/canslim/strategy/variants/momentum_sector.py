"""Momentum sector concentration helper (Issue #56, Stage 3).

Stage 3 caps the number of concurrent open positions per GICS
Industry Group. Default cap = 2 (O'Neil MarketSmith canonical
recommendation in "How to Make Money in Stocks").

The helper lives outside ``strategy.plan_entries`` so the canon
path is byte-identical when the caller passes
``sector_cap=None`` (PR50/PR54 invariance pattern). The cap itself
is enforced by post-filtering the ``eligible`` list returned by
``scan_candidates``: each candidate is checked against the
``portfolio.positions`` industry-group bucket and dropped if the
bucket is already at the cap.

Sector mapping source: ``<cache_dir>/universe/universe.parquet``
``industry`` column populated by ``scripts.build_universe`` from
FMP /stable/profile. GICS Sector / Industry / Industry-Group are
all surfaced there.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from canslim.strategy.portfolio import Portfolio


@dataclass(frozen=True, slots=True)
class SectorCapConfig:
    """Stage-3 sector cap config wrapping the parsed industry map.

    The map is built once per backtest run (by the engine wiring in
    ``scripts/run_backtest.py``) and passed into ``plan_entries`` so
    the strategy function stays pure / cacheable.
    """

    max_per_sector_group: int
    industry_by_symbol: dict[str, str]


def load_industry_map(cache_dir: Path) -> dict[str, str]:
    """Read ``industry`` column from ``universe.parquet``.

    Returns an empty dict when the parquet is missing — callers
    treat the missing-data case as "no sector cap" so the variant
    degrades gracefully instead of refusing to run.
    """
    import polars as pl

    path = cache_dir / "universe" / "universe.parquet"
    if not path.is_file():
        return {}
    df = pl.read_parquet(path)
    if "symbol" not in df.columns or "industry" not in df.columns:
        return {}
    out: dict[str, str] = {}
    for row in df.iter_rows(named=True):
        sym = row.get("symbol")
        industry = row.get("industry")
        if sym is None or industry is None:
            continue
        out[str(sym).upper()] = str(industry)
    return out


def filter_eligible_by_sector_cap(
    *,
    eligible: list[tuple[str, float]],
    portfolio: Portfolio,
    config: SectorCapConfig,
) -> tuple[list[tuple[str, float]], dict[str, int]]:
    """Drop candidates whose industry group is already at the cap.

    Returns ``(filtered_eligible, dropped_by_industry)``. The
    ``dropped_by_industry`` mapping is for audit-line emission so
    operators can see which industries blew the cap. Order of
    ``eligible`` is preserved for the symbols that survive.
    """
    industry_count: dict[str, int] = {}
    for sym in portfolio.positions:
        ind = config.industry_by_symbol.get(sym.upper())
        if ind is None:
            continue
        industry_count[ind] = industry_count.get(ind, 0) + 1

    out: list[tuple[str, float]] = []
    dropped: dict[str, int] = {}
    for sym, pivot in eligible:
        ind = config.industry_by_symbol.get(sym.upper())
        if ind is None:
            # Unmapped symbol — preserve PR55 behaviour (no cap).
            out.append((sym, pivot))
            continue
        if industry_count.get(ind, 0) >= config.max_per_sector_group:
            dropped[ind] = dropped.get(ind, 0) + 1
            continue
        out.append((sym, pivot))
        # Pretend the candidate is filled so a second candidate in
        # the same industry on the same bar respects the cap.
        industry_count[ind] = industry_count.get(ind, 0) + 1
    return out, dropped


__all__ = [
    "SectorCapConfig",
    "filter_eligible_by_sector_cap",
    "load_industry_map",
]
