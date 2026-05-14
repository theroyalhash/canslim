"""Tests for the O'Neill A1 exception clause (PR15).

Covers:
  1. Literal mode unchanged (max_negative_years_in_5y=0).
  2-7. Exception mode behaviours (happy path, recent-high fail, too-many
       negatives, insufficient history, CAGR still enforced, non-positive
       base year).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from canslim.data.fmp_client import IncomeStatement
from canslim.data.fundamentals import (
    annual_eps_cagr_3y,
    evaluate_a1_o_neill,
)


def _row(period_end: date, eps: float, *, accepted_offset_days: int = 30) -> IncomeStatement:
    """Build an annual IncomeStatement row with a deterministic accepted_date."""
    accepted = datetime.combine(period_end, datetime.min.time(), tzinfo=UTC)
    # acceptedDate must be > period_end. 30 days after FY end matches a
    # typical 10-K filing window.
    return IncomeStatement(
        symbol="TEST",
        period="FY",
        period_end=period_end,
        accepted_date=accepted + timedelta(days=accepted_offset_days),
        fiscal_year=str(period_end.year),
        calendar_year=str(period_end.year),
        eps=eps,
        eps_diluted=eps,
        revenue=1_000_000.0,
        net_income=eps * 1_000_000.0,
    )


def _series_5y(eps_values: list[float], *, end_year: int = 2024) -> list[IncomeStatement]:
    """Build a 5-year EPS series ending at `end_year-12-31` in chronological order.

    `eps_values` is oldest-first: index 0 = end_year-4, index 4 = end_year.
    """
    if len(eps_values) != 5:
        raise ValueError("expected 5 EPS values for a 5-year series")
    rows = []
    for i, eps in enumerate(eps_values):
        rows.append(_row(date(end_year - 4 + i, 12, 31), eps))
    return rows


# ---------------------------------------------------------------------------
# 1. Literal mode unchanged
# ---------------------------------------------------------------------------


def test_literal_mode_unchanged_when_override_inactive() -> None:
    """When max_negative_years_in_5y=0, `evaluate_a` (gates.py) must call the
    literal helper. Here we assert the helper itself still behaves as PR13:
    one negative year in last 4 -> None (fails)."""
    series = _series_5y([1.0, 1.1, -0.10, 1.5, 1.8])  # last 4 = [1.1, -.1, 1.5, 1.8]
    bar = date(2025, 6, 1)
    cagr = annual_eps_cagr_3y(series, bar_date=bar, require_all_positive=True)
    assert cagr is None  # negative year in last 4 -> literal canon fails


# ---------------------------------------------------------------------------
# 2. Exception mode -- happy path
# ---------------------------------------------------------------------------


def test_exception_happy_path_one_negative_recent_high() -> None:
    # EPS [0.50, -0.20, 0.80, 1.10, 1.50]: 1 negative, current at new high.
    # CAGR over last 4 (last_3y spans on [-0.20, 0.80, 1.10, 1.50]) -- first
    # year of CAGR window is -0.20, which is non-positive → cagr_base_negative.
    # To get a happy path we need the CAGR base (4 spans back from end) > 0.
    series = _series_5y([1.00, -0.20, 0.80, 1.10, 1.50])
    bar = date(2025, 6, 1)
    # CAGR window = last 4 = [-0.20, 0.80, 1.10, 1.50]. Base is negative.
    res = evaluate_a1_o_neill(
        series,
        bar_date=bar,
        max_negative_years_in_5y=1,
        require_recent_high_year=True,
        min_cagr_3y=0.25,
    )
    assert res.passed is False
    assert res.reason == "a1.cagr_base_negative"

    # Now move the negative year to the OLDEST slot so CAGR window stays
    # positive-base: EPS [-0.10, 0.80, 1.00, 1.20, 1.60]. CAGR window = last 4
    # = [0.80, 1.00, 1.20, 1.60], base 0.80 -> CAGR = (1.6/0.8)^(1/3)-1 ~ 25.99%.
    series = _series_5y([-0.10, 0.80, 1.00, 1.20, 1.60])
    res = evaluate_a1_o_neill(
        series,
        bar_date=bar,
        max_negative_years_in_5y=1,
        require_recent_high_year=True,
        min_cagr_3y=0.25,
    )
    assert res.passed is True
    assert res.reason == "a1.pass"
    assert res.cagr is not None
    assert res.cagr == pytest.approx(0.2599, abs=0.001)


# ---------------------------------------------------------------------------
# 3. Recent-high fails
# ---------------------------------------------------------------------------


def test_exception_recent_high_fails() -> None:
    # EPS [1.50, 0.80, 0.90, 1.10, 1.20]: 0 negatives, current 1.20 < max(1.50).
    series = _series_5y([1.50, 0.80, 0.90, 1.10, 1.20])
    res = evaluate_a1_o_neill(
        series,
        bar_date=date(2025, 6, 1),
        max_negative_years_in_5y=1,
        require_recent_high_year=True,
        min_cagr_3y=0.25,
    )
    assert res.passed is False
    assert res.reason == "a1.not_recent_high"


# ---------------------------------------------------------------------------
# 4. Too many negatives
# ---------------------------------------------------------------------------


def test_exception_too_many_negatives() -> None:
    # EPS [-0.10, 0.20, -0.30, 0.80, 1.00]: 2 negatives, allowed 1.
    series = _series_5y([-0.10, 0.20, -0.30, 0.80, 1.00])
    res = evaluate_a1_o_neill(
        series,
        bar_date=date(2025, 6, 1),
        max_negative_years_in_5y=1,
        require_recent_high_year=True,
        min_cagr_3y=0.25,
    )
    assert res.passed is False
    assert res.reason == "a1.too_many_negative_years_in_5y=2"


# ---------------------------------------------------------------------------
# 5. Insufficient 5y history
# ---------------------------------------------------------------------------


def test_exception_insufficient_history() -> None:
    # Only 3 years available (we synthesise 3 rows).
    series = [
        _row(date(2022, 12, 31), 0.50),
        _row(date(2023, 12, 31), 0.80),
        _row(date(2024, 12, 31), 1.00),
    ]
    res = evaluate_a1_o_neill(
        series,
        bar_date=date(2025, 6, 1),
        max_negative_years_in_5y=1,
        require_recent_high_year=True,
        min_cagr_3y=0.25,
    )
    assert res.passed is False
    assert res.reason == "a1.insufficient_5y_history"
    assert res.cagr is None


# ---------------------------------------------------------------------------
# 6. CAGR still enforced under exception mode
# ---------------------------------------------------------------------------


def test_exception_cagr_below_threshold() -> None:
    # EPS [0.10, 0.50, 0.80, 0.90, 1.00]: 0 negatives, current = new high,
    # but 3y CAGR on last 4 = (1.00/0.50)^(1/3)-1 = 25.99%. Use min_cagr=0.30
    # to force a fail.
    series = _series_5y([0.10, 0.50, 0.80, 0.90, 1.00])
    res = evaluate_a1_o_neill(
        series,
        bar_date=date(2025, 6, 1),
        max_negative_years_in_5y=1,
        require_recent_high_year=True,
        min_cagr_3y=0.30,
    )
    assert res.passed is False
    assert res.reason.startswith("a1.cagr_below_threshold=")
    assert res.cagr is not None
    assert res.cagr < 0.30


# ---------------------------------------------------------------------------
# 7. Non-positive base year (owner decision: do NOT slide the window)
# ---------------------------------------------------------------------------


def test_exception_non_positive_base_year_fails() -> None:
    # EPS [0.50, -0.10, 0.20, 0.80, 1.00]: 1 negative, current = new high, CAGR
    # window = last 4 = [-0.10, 0.20, 0.80, 1.00]. Base is negative -> fail
    # with `a1.cagr_base_negative`, NOT a sliding-window pass.
    series = _series_5y([0.50, -0.10, 0.20, 0.80, 1.00])
    res = evaluate_a1_o_neill(
        series,
        bar_date=date(2025, 6, 1),
        max_negative_years_in_5y=1,
        require_recent_high_year=True,
        min_cagr_3y=0.25,
    )
    assert res.passed is False
    assert res.reason == "a1.cagr_base_negative"
    assert res.cagr is None


# ---------------------------------------------------------------------------
# Bonus: require_recent_high_year=False relaxes the new-high check
# ---------------------------------------------------------------------------


def test_exception_recent_high_optional() -> None:
    # Same series as test #3 (current 1.20 < max prior 1.50), but with
    # require_recent_high_year=False the gate ignores the new-high check.
    series = _series_5y([1.50, 0.80, 0.90, 1.10, 1.20])
    res = evaluate_a1_o_neill(
        series,
        bar_date=date(2025, 6, 1),
        max_negative_years_in_5y=1,
        require_recent_high_year=False,
        min_cagr_3y=0.10,
    )
    # CAGR window = [0.80, 0.90, 1.10, 1.20], CAGR = (1.2/0.8)^(1/3)-1 ~ 14.5%.
    assert res.passed is True
    assert res.reason == "a1.pass"
    assert res.cagr is not None
    assert res.cagr == pytest.approx(0.1447, abs=0.001)
