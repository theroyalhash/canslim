"""Composite scoring helpers for non-canon strategy variants (PR46).

The canonical CAN SLIM gates in ``canslim.strategy.gates`` do NOT call
into this module - invariance for the default canon path requires that.
Variants under ``canslim.strategy.variants/`` consume these helpers
freely (e.g. SEPA composite R / Q scores, future composite variants).

Each helper is pure: it takes whatever fundamental rows or feature
values it needs and returns a scalar plus an audit-friendly status
string. PIT correctness is the caller's responsibility (filter rows
by ``accepted_date`` before passing in).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Final

from canslim.data.fmp_client import IncomeStatement, KeyMetric
from canslim.data.fundamentals import _as_eps_points, _eligible_by_accepted
from canslim.data.fundamentals_cache import FundamentalsEndpoint, load
from canslim.strategy.gates import _income_frame_to_records

# Constants used by the composite helpers. PLR2004 forbids hard-coded
# magic comparisons; keeping them named here is the cheapest fix and
# also makes the spec easier to grep.
_MIN_YOY_PAIR_HISTORY: Final[int] = 6  # 4-quarter prior + 1-quarter back = 5 minimum
_EPS_ZERO_EPS: Final[float] = 1e-9
_MIN_MARGIN_ROWS: Final[int] = 2
_MIN_SALES_ROWS: Final[int] = 2


def _load_quarterly_income(cache_dir: Path, symbol: str) -> list[IncomeStatement]:
    """Read income_quarter parquet and parse into IncomeStatement records."""
    frame = load(cache_dir, FundamentalsEndpoint.INCOME_QUARTER, symbol)
    return _income_frame_to_records(frame)


def _load_annual_income(cache_dir: Path, symbol: str) -> list[IncomeStatement]:
    """Read income_annual parquet and parse into IncomeStatement records."""
    frame = load(cache_dir, FundamentalsEndpoint.INCOME_ANNUAL, symbol)
    return _income_frame_to_records(frame)


def _load_key_metrics(cache_dir: Path, symbol: str) -> list[KeyMetric]:
    """Read key_metrics_annual rows; format mirrors the gates.py path."""
    frame = load(cache_dir, FundamentalsEndpoint.KEY_METRICS_ANNUAL, symbol)
    out: list[KeyMetric] = []
    if frame.is_empty():
        return out
    for row in frame.to_dicts():
        out.append(
            KeyMetric(
                symbol=row["symbol"],
                period_end=row["period_end"],
                period=row.get("period_label") or row.get("period_type") or "",
                roe=row.get("roe"),
                accepted_date=row.get("accepted_date"),
                debt_to_equity=row.get("debt_to_equity"),
                current_ratio=row.get("current_ratio"),
                gross_profit_margin=row.get("gross_profit_margin"),
                operating_profit_margin=row.get("operating_profit_margin"),
                net_profit_margin=row.get("net_profit_margin"),
                return_on_assets=row.get("return_on_assets"),
            )
        )
    return out


# ---------------------------------------------------------------------------
# Composite R - RS + EPS YoY + EPS YoY acceleration (SEPA)
# ---------------------------------------------------------------------------


def quarterly_eps_yoy_pair(  # noqa: PLR0911 -- each early return is a distinct missing-data case
    quarterly_rows: Sequence[IncomeStatement],
    *,
    as_of: date,
) -> tuple[float | None, float | None]:
    """Return (latest_yoy, prior_yoy) or (None, None) on miss.

    Both values use the same same-quarter-prior-year match used by
    ``canslim.data.fundamentals.quarterly_eps_yoy``. ``prior_yoy`` is
    the YoY one quarter behind the latest - used by SEPA for the
    acceleration term.
    """
    pts = _eligible_by_accepted(_as_eps_points(quarterly_rows), bar_date=as_of)
    if len(pts) < _MIN_YOY_PAIR_HISTORY:
        return None, None
    latest = max(pts, key=lambda p: p.accepted_date)
    # Latest YoY.
    target_year = latest.period_end.year - 1
    target_month = latest.period_end.month
    prior_year_candidates = [
        p
        for p in pts
        if p.period_end.year == target_year and abs(p.period_end.month - target_month) <= 1
    ]
    if not prior_year_candidates:
        return None, None
    prior_year = max(prior_year_candidates, key=lambda p: p.period_end)
    if abs(prior_year.eps) < _EPS_ZERO_EPS:
        return None, None
    latest_yoy = (latest.eps - prior_year.eps) / abs(prior_year.eps)

    # One quarter back - the prior YoY.
    prior_q_candidates = [p for p in pts if p.period_end < latest.period_end]
    if not prior_q_candidates:
        return latest_yoy, None
    one_q_back = max(prior_q_candidates, key=lambda p: p.period_end)
    obb_target_year = one_q_back.period_end.year - 1
    obb_target_month = one_q_back.period_end.month
    obb_candidates = [
        p
        for p in pts
        if p.period_end.year == obb_target_year and abs(p.period_end.month - obb_target_month) <= 1
    ]
    if not obb_candidates:
        return latest_yoy, None
    obb_prior = max(obb_candidates, key=lambda p: p.period_end)
    if abs(obb_prior.eps) < _EPS_ZERO_EPS:
        return latest_yoy, None
    prior_yoy = (one_q_back.eps - obb_prior.eps) / abs(obb_prior.eps)
    return latest_yoy, prior_yoy


def composite_r_score(
    *,
    rs_rank_252: float,
    eps_yoy: float,
    eps_yoy_prior: float | None,
    weight_rs: float,
    weight_eps_yoy: float,
    weight_eps_accel: float,
    eps_yoy_normaliser: float,
) -> float:
    """SEPA composite R score, formula per Issue #46 section 2.2."""
    eps_yoy_norm = max(0.0, min(eps_yoy / eps_yoy_normaliser, 2.0))
    if eps_yoy_prior is None:
        accel_norm = 1.0
    else:
        accel = eps_yoy - eps_yoy_prior
        accel_norm = max(-1.0, min(accel, 1.0)) + 1.0  # shift to [0, 2]
    return weight_rs * rs_rank_252 + weight_eps_yoy * eps_yoy_norm + weight_eps_accel * accel_norm


# ---------------------------------------------------------------------------
# Composite Q - margin trend + sales YoY + earnings consistency (SEPA)
# ---------------------------------------------------------------------------


def margin_trend_score(key_metrics: Sequence[KeyMetric], *, as_of: date) -> float:
    """Return 1.0 if latest gross margin > prior, 0.5 if equal, else 0.0.

    Falls back to 0.5 (neutral) when we have fewer than two eligible
    annual rows. ``no_data`` is signalled by the caller through a
    separate reason code, not by silently failing the Q gate.
    """
    eligible = [
        km
        for km in key_metrics
        if km.accepted_date is not None and km.accepted_date.date() <= as_of
    ]
    eligible.sort(key=lambda km: km.period_end)
    margins = [km.gross_profit_margin for km in eligible if km.gross_profit_margin is not None]
    if len(margins) < _MIN_MARGIN_ROWS:
        return 0.5
    if margins[-1] > margins[-2]:
        return 1.0
    if margins[-1] == margins[-2]:
        return 0.5
    return 0.0


def sales_yoy_score(
    annual_rows: Sequence[IncomeStatement],
    *,
    as_of: date,
    normaliser: float,
) -> float | None:
    """Normalised sales YoY (latest two fiscal years).

    Returns None when we cannot compute the YoY (no rows, only one row,
    or prior-year revenue near zero). The caller decides how to fold a
    None into the composite - the SEPA variant raises a dedicated
    reason upstream.
    """
    eligible = [
        row
        for row in annual_rows
        if row.accepted_date is not None and row.accepted_date.date() <= as_of
    ]
    eligible.sort(key=lambda row: row.period_end)
    revenues = [row.revenue for row in eligible if row.revenue is not None]
    if len(revenues) < _MIN_SALES_ROWS:
        return None
    prior, latest = revenues[-2], revenues[-1]
    if abs(prior) < 1.0:
        return None
    yoy = (latest - prior) / abs(prior)
    return max(0.0, min(yoy / normaliser, 2.0))


def earnings_consistency_score(
    quarterly_rows: Sequence[IncomeStatement],
    *,
    as_of: date,
    window: int = 8,
) -> tuple[float, int, int]:
    """Return (score, n_positive, n_with_data) over the last `window` quarters.

    Score follows the Issue #46 section 2.3 spec: 1.0 if every quarter
    has positive net income, 0.5 if >= 6/8 are positive, else 0.0.
    Quarters with null net_income do not count toward either bucket.
    """
    eligible = [
        row
        for row in quarterly_rows
        if row.accepted_date is not None and row.accepted_date.date() <= as_of
    ]
    eligible.sort(key=lambda row: row.period_end, reverse=True)
    series = eligible[:window]
    n_with_data = sum(1 for r in series if r.net_income is not None)
    n_positive = sum(1 for r in series if r.net_income is not None and r.net_income > 0)
    if n_with_data >= window and n_positive == window:
        return 1.0, n_positive, n_with_data
    if n_positive >= max(1, window - 2):
        return 0.5, n_positive, n_with_data
    return 0.0, n_positive, n_with_data


__all__ = [
    "_load_annual_income",
    "_load_key_metrics",
    "_load_quarterly_income",
    "composite_r_score",
    "earnings_consistency_score",
    "margin_trend_score",
    "quarterly_eps_yoy_pair",
    "sales_yoy_score",
]
