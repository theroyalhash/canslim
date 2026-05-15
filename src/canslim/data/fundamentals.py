"""PIT EPS / ROE accessors anchored by `acceptedDate`.

Critical PIT rule (v1 lesson): For a given bar_date d, eligible rows are
those with `accepted_date <= d` (for income statements) and
`period_end <= d` (for ROE — owner-approved per SPEC § A-gate a3).

Using period-end as the income-statement PIT anchor leaks ~0.4 Calmar.
DO NOT change this without a canon-change/... PR.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import polars as pl

from canslim.data.fmp_client import IncomeStatement, KeyMetric
from canslim.data.fundamentals_cache import (
    FundamentalsEndpoint,
    parquet_path,
)

# Minimum row counts for PIT computations (book canon).
MIN_ANNUAL_ROWS_FOR_3Y_CAGR = 4  # 4 points -> 3 year-over-year spans
MIN_QUARTERS_FOR_TTM_YOY = 8  # last 4 + prior 4


@dataclass(frozen=True, slots=True)
class EPSPoint:
    """A single EPS data point in a PIT-correct series."""

    period_end: date
    accepted_date: datetime
    eps: float


def _as_eps_points(rows: Sequence[IncomeStatement]) -> list[EPSPoint]:
    out: list[EPSPoint] = []
    for r in rows:
        v = r.eps_diluted if r.eps_diluted is not None else r.eps
        if v is None:
            continue
        # accepted_date is Optional on the dataclass (PR26: FMP guard at the
        # parse layer can produce None when FMP shipped non-credible data).
        # In practice every IncomeStatement reaching us here was rehydrated
        # from parquet, where `_pit_anchor` has already replaced None with
        # the period_end + 45d fallback — so the None branch should never
        # fire on a live cache. Skip defensively rather than crash.
        if r.accepted_date is None:
            continue
        out.append(EPSPoint(period_end=r.period_end, accepted_date=r.accepted_date, eps=v))
    out.sort(key=lambda p: p.accepted_date)
    return out


def _eligible_by_accepted(
    points: Sequence[EPSPoint],
    *,
    bar_date: date,
) -> list[EPSPoint]:
    """Filter to points with accepted_date.date() <= bar_date."""
    cutoff = datetime.combine(bar_date, time.max, tzinfo=UTC)
    return [p for p in points if p.accepted_date <= cutoff]


def quarterly_eps_yoy(
    quarterly: Sequence[IncomeStatement],
    *,
    bar_date: date,
) -> float | None:
    """Quarterly EPS YoY available as of `bar_date` (anchor: acceptedDate).

    Formula: (eps[t] - eps[t-4]) / abs(eps[t-4]) where t = latest accepted
    quarter with accepted_date <= bar_date, and t-4 is the 4-quarters-prior
    period (by period_end, not acceptedDate).

    Returns None if insufficient history or zero denominator.
    """
    pts = _eligible_by_accepted(_as_eps_points(quarterly), bar_date=bar_date)
    if not pts:
        return None
    latest = max(pts, key=lambda p: p.accepted_date)
    # Find period 4 quarters earlier by period_end (calendar year - 1, same fiscal quarter).
    target_year = latest.period_end.year - 1
    target_month = latest.period_end.month
    # Pick the eligible point whose period_end matches (year-1, same quarter window).
    candidates = [
        p
        for p in pts
        if p.period_end.year == target_year and abs(p.period_end.month - target_month) <= 1
    ]
    if not candidates:
        return None
    prior = max(candidates, key=lambda p: p.period_end)
    if prior.eps == 0:
        return None
    return (latest.eps - prior.eps) / abs(prior.eps)


def quarterly_yoy_acceleration(
    quarterly: Sequence[IncomeStatement],
    *,
    bar_date: date,
) -> bool | None:
    """C-gate c2: current quarter YoY >= prior quarter YoY.

    Returns None when there isn't enough history to compute two consecutive YoYs.
    """
    cur = quarterly_eps_yoy(quarterly, bar_date=bar_date)
    if cur is None:
        return None
    # Roll bar_date back to just before the latest accepted quarter to compute prior YoY.
    pts = _eligible_by_accepted(_as_eps_points(quarterly), bar_date=bar_date)
    if not pts:
        return None
    latest = max(pts, key=lambda p: p.accepted_date)
    prior_bar = (latest.accepted_date - _ONE_DAY).date()
    prior = quarterly_eps_yoy(quarterly, bar_date=prior_bar)
    if prior is None:
        return None
    return cur >= prior


def annual_eps_cagr_3y(
    annual: Sequence[IncomeStatement],
    *,
    bar_date: date,
    require_all_positive: bool = True,
) -> float | None:
    """3-year EPS CAGR available as of `bar_date`.

    Picks the most recent 4 annual rows (3 spans) with accepted_date <= bar_date.
    If `require_all_positive` and any year is non-positive, returns None
    (book canon: any negative year fails A-gate).
    """
    pts = _eligible_by_accepted(_as_eps_points(annual), bar_date=bar_date)
    if len(pts) < MIN_ANNUAL_ROWS_FOR_3Y_CAGR:
        return None
    # Sort by period_end ascending then take last 4 distinct fiscal years.
    by_period = sorted(pts, key=lambda p: p.period_end)
    series = by_period[-4:]
    if require_all_positive and any(p.eps <= 0 for p in series):
        return None
    first, last = series[0].eps, series[-1].eps
    if first == 0:
        return None
    # 3 years of growth across 4 points.
    ratio: float = float(last) / float(first)
    if ratio <= 0:
        return None
    cagr: float = ratio ** (1 / 3) - 1
    return cagr


def ttm_eps_yoy(
    quarterly: Sequence[IncomeStatement],
    *,
    bar_date: date,
) -> float | None:
    """TTM EPS YoY: sum of last 4 accepted quarters vs prior 4."""
    pts = _eligible_by_accepted(_as_eps_points(quarterly), bar_date=bar_date)
    if len(pts) < MIN_QUARTERS_FOR_TTM_YOY:
        return None
    by_period = sorted(pts, key=lambda p: p.period_end)
    last_4 = by_period[-4:]
    prior_4 = by_period[-8:-4]
    cur = sum(p.eps for p in last_4)
    prev = sum(p.eps for p in prior_4)
    if prev == 0:
        return None
    return (cur - prev) / abs(prev)


def latest_roe(
    annual_roe: Sequence[KeyMetric],
    *,
    bar_date: date,
) -> float | None:
    """Latest ROE with `period_end <= bar_date` (SPEC: a3 anchors by period)."""
    eligible = [m for m in annual_roe if m.period_end <= bar_date and m.roe is not None]
    if not eligible:
        return None
    latest = max(eligible, key=lambda m: m.period_end)
    # `roe` is `float | None`; we filtered `is not None` above, so cast for mypy.
    assert latest.roe is not None
    return latest.roe


_ONE_DAY = timedelta(days=1)


# -----------------------------------------------------------------------------
# `as_of(symbol, bar_date)` snapshot — PIT join across all four endpoints.
# -----------------------------------------------------------------------------
#
# Contract (committed in PR12 review):
#   For each endpoint we filter rows where `accepted_date <= bar_date`, sort
#   ascending by (period_end, accepted_date), and for each fiscal period keep
#   the latest accepted row. When two rows have identical accepted_date we
#   tiebreak `pit_estimated=False` over `pit_estimated=True` so a real filing
#   wins over an estimated fallback.
#
# Returned shape: a flat dict with the most recent per-endpoint values, plus
# per-endpoint `pit_estimated` flags so the caller can drop estimated facts
# when desired.


@dataclass(frozen=True, slots=True)
class FundamentalsSnapshot:
    """PIT-correct snapshot of all four fundamental endpoints at `bar_date`."""

    symbol: str
    bar_date: date
    # Latest quarterly income facts (eps_diluted / revenue / net_income).
    eps_q: float | None
    eps_diluted_q: float | None
    revenue_q: float | None
    net_income_q: float | None
    period_end_q: date | None
    eps_q_pit_estimated: bool
    # Latest annual income facts.
    eps_a: float | None
    revenue_a: float | None
    period_end_a: date | None
    eps_a_pit_estimated: bool
    # Latest annual key-metrics (ROE etc.).
    roe: float | None
    debt_to_equity_km: float | None
    return_on_assets_km: float | None
    period_end_km: date | None
    km_pit_estimated: bool
    # Latest annual ratios.
    debt_to_equity_r: float | None
    current_ratio_r: float | None
    gross_profit_margin_r: float | None
    operating_profit_margin_r: float | None
    net_profit_margin_r: float | None
    period_end_r: date | None
    ratios_pit_estimated: bool


def _latest_per_period(
    df: pl.DataFrame,
) -> pl.DataFrame:
    """Apply the latest-accepted-with-real-over-estimated tiebreak.

    Sort by (period_end, accepted_date, pit_estimated). With
    `pit_estimated=False` sorted first (False=0 < True=1), `keep='last'` on
    unique(period_end) keeps the latest accepted; in the rare case where two
    rows share the same accepted_date the False (real) row wins because it
    sorts earlier and `keep='last'` happens to favour the later sort key.

    Hold on — we want the latest accepted, and among ties prefer real over
    estimated. So we sort by `accepted_date` ascending and `pit_estimated`
    descending (estimated first), then `keep='last'` on `period_end` picks
    the row with the most-recent accepted AND, on tie, the False row.
    """
    if df.is_empty():
        return df
    return (
        df.sort(
            ["period_end", "accepted_date", "pit_estimated"],
            descending=[False, False, True],
        )
        .unique(subset=["period_end"], keep="last", maintain_order=True)
        .sort("period_end")
    )


def _filter_pit(
    df: pl.DataFrame,
    *,
    bar_date: date,
) -> pl.DataFrame:
    """Keep only rows with `accepted_date.date() <= bar_date`."""
    if df.is_empty():
        return df
    cutoff = datetime.combine(bar_date, time.max, tzinfo=UTC)
    return df.filter(pl.col("accepted_date") <= cutoff)


def _load_endpoint_pit(
    cache_dir: Path,
    endpoint: FundamentalsEndpoint,
    symbol: str,
    bar_date: date,
) -> pl.DataFrame:
    """Load + PIT-filter + tiebreak for a single endpoint. Empty if absent."""
    path = parquet_path(cache_dir, endpoint, symbol)
    if not path.is_file():
        return pl.DataFrame()
    df = pl.read_parquet(path)
    df = _filter_pit(df, bar_date=bar_date)
    return _latest_per_period(df)


def _last_or_none(df: pl.DataFrame, column: str) -> object:
    if df.is_empty():
        return None
    return df.select(pl.col(column).last()).item()


def as_of(
    cache_dir: Path,
    symbol: str,
    *,
    bar_date: date,
) -> FundamentalsSnapshot:
    """PIT snapshot of `symbol` across all four endpoints at `bar_date`.

    Returns a `FundamentalsSnapshot` with the latest accepted facts per
    endpoint. Fields are None when the underlying endpoint has no row
    eligible at `bar_date`. The `*_pit_estimated` flags surface the
    estimated-fallback rows for callers that want to drop them.
    """
    iq = _load_endpoint_pit(cache_dir, FundamentalsEndpoint.INCOME_QUARTER, symbol, bar_date)
    ia = _load_endpoint_pit(cache_dir, FundamentalsEndpoint.INCOME_ANNUAL, symbol, bar_date)
    km = _load_endpoint_pit(cache_dir, FundamentalsEndpoint.KEY_METRICS_ANNUAL, symbol, bar_date)
    rt = _load_endpoint_pit(cache_dir, FundamentalsEndpoint.RATIOS_ANNUAL, symbol, bar_date)

    return FundamentalsSnapshot(
        symbol=symbol.upper(),
        bar_date=bar_date,
        eps_q=_last_or_none(iq, "eps"),  # type: ignore[arg-type]
        eps_diluted_q=_last_or_none(iq, "eps_diluted"),  # type: ignore[arg-type]
        revenue_q=_last_or_none(iq, "revenue"),  # type: ignore[arg-type]
        net_income_q=_last_or_none(iq, "net_income"),  # type: ignore[arg-type]
        period_end_q=_last_or_none(iq, "period_end"),  # type: ignore[arg-type]
        eps_q_pit_estimated=bool(_last_or_none(iq, "pit_estimated") or False),
        eps_a=_last_or_none(ia, "eps"),  # type: ignore[arg-type]
        revenue_a=_last_or_none(ia, "revenue"),  # type: ignore[arg-type]
        period_end_a=_last_or_none(ia, "period_end"),  # type: ignore[arg-type]
        eps_a_pit_estimated=bool(_last_or_none(ia, "pit_estimated") or False),
        roe=_last_or_none(km, "roe"),  # type: ignore[arg-type]
        debt_to_equity_km=_last_or_none(km, "debt_to_equity"),  # type: ignore[arg-type]
        return_on_assets_km=_last_or_none(km, "return_on_assets"),  # type: ignore[arg-type]
        period_end_km=_last_or_none(km, "period_end"),  # type: ignore[arg-type]
        km_pit_estimated=bool(_last_or_none(km, "pit_estimated") or False),
        debt_to_equity_r=_last_or_none(rt, "debt_to_equity"),  # type: ignore[arg-type]
        current_ratio_r=_last_or_none(rt, "current_ratio"),  # type: ignore[arg-type]
        gross_profit_margin_r=_last_or_none(rt, "gross_profit_margin"),  # type: ignore[arg-type]
        operating_profit_margin_r=_last_or_none(rt, "operating_profit_margin"),  # type: ignore[arg-type]
        net_profit_margin_r=_last_or_none(rt, "net_profit_margin"),  # type: ignore[arg-type]
        period_end_r=_last_or_none(rt, "period_end"),  # type: ignore[arg-type]
        ratios_pit_estimated=bool(_last_or_none(rt, "pit_estimated") or False),
    )


def quarterly_history(
    cache_dir: Path,
    symbol: str,
    *,
    bar_date: date,
    n: int = 8,
) -> pl.DataFrame:
    """PIT-eligible quarterly income history (latest `n` periods).

    Used by the C-gate which needs both the latest quarter and the
    prior-year quarter for YoY math. Returns rows sorted by `period_end`
    ascending; empty frame when no eligible history.
    """
    df = _load_endpoint_pit(cache_dir, FundamentalsEndpoint.INCOME_QUARTER, symbol, bar_date)
    if df.is_empty():
        return df
    return df.tail(n)


def annual_history(
    cache_dir: Path,
    symbol: str,
    *,
    bar_date: date,
    n: int = 5,
) -> pl.DataFrame:
    """PIT-eligible annual income history (latest `n` fiscal years)."""
    df = _load_endpoint_pit(cache_dir, FundamentalsEndpoint.INCOME_ANNUAL, symbol, bar_date)
    if df.is_empty():
        return df
    return df.tail(n)


__all__ = [
    "EPSPoint",
    "FundamentalsSnapshot",
    "annual_eps_cagr_3y",
    "annual_history",
    "as_of",
    "latest_roe",
    "quarterly_eps_yoy",
    "quarterly_history",
    "quarterly_yoy_acceleration",
    "ttm_eps_yoy",
]
