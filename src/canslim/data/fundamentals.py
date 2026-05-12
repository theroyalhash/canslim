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

from canslim.data.fmp_client import IncomeStatement, KeyMetric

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


__all__ = [
    "EPSPoint",
    "annual_eps_cagr_3y",
    "latest_roe",
    "quarterly_eps_yoy",
    "quarterly_yoy_acceleration",
    "ttm_eps_yoy",
]
