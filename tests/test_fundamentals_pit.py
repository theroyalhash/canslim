"""PIT accessor unit + property tests.

Critical invariants:
  1. No accessor returns a value that depends on data with
     `accepted_date > bar_date` (income) or `period_end > bar_date` (ROE).
  2. Quarterly YoY and TTM YoY are continuous: moving bar_date forward by
     1 day cannot make a previously-defined value vanish (unless the next
     accepted row shifts the latest quarter).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from canslim.data.fmp_client import IncomeStatement, KeyMetric
from canslim.data.fundamentals import (
    annual_eps_cagr_3y,
    latest_roe,
    quarterly_eps_yoy,
    quarterly_yoy_acceleration,
    ttm_eps_yoy,
)

# -------------------- Unit tests on fixture series --------------------


def test_quarterly_yoy_returns_none_before_first_accepted(
    quarterly_series: list[IncomeStatement],
) -> None:
    # earliest accepted is ~end of Apr 2022; before that we have nothing.
    assert quarterly_eps_yoy(quarterly_series, bar_date=date(2020, 1, 1)) is None


def test_quarterly_yoy_basic(quarterly_series: list[IncomeStatement]) -> None:
    # As of mid-2024, latest quarter is Q1 2024 (eps 1.70). YoY against Q1 2023 (1.30).
    yoy = quarterly_eps_yoy(quarterly_series, bar_date=date(2024, 6, 1))
    assert yoy is not None
    assert yoy == pytest.approx((1.70 - 1.30) / 1.30, rel=1e-6)


def test_quarterly_yoy_does_not_leak_future(
    quarterly_series: list[IncomeStatement],
) -> None:
    # On bar_date = 2023-04-15, only Q4 2022 (eps 1.20) is accepted (the Q1 2023
    # row in our fixture is accepted ~end of April). So we expect YoY computed
    # using Q4 2022 vs Q4 2021 (1.20 vs 0.96 if our fixture had it). Our fixture
    # starts at Q1 2022, so latest accepted is Q4 2022 and YoY=None (no Q4 2021).
    yoy = quarterly_eps_yoy(quarterly_series, bar_date=date(2023, 4, 15))
    assert yoy is None  # insufficient YoY pair


def test_quarterly_yoy_acceleration_required(
    quarterly_series: list[IncomeStatement],
) -> None:
    # As of 2024-06-01, current YoY (Q1 2024 vs Q1 2023) = +30.77%.
    # Prior YoY (Q4 2023 vs Q4 2022) = (1.60-1.20)/1.20 = +33.33%.
    # So acceleration should be FALSE (current is slightly lower than prior).
    accel = quarterly_yoy_acceleration(quarterly_series, bar_date=date(2024, 6, 1))
    assert accel is False


def test_annual_cagr_3y(annual_series: list[IncomeStatement]) -> None:
    # As of late 2024, latest 4 annual rows: 2020..2023 -> CAGR from 1.20 to 2.50.
    cagr = annual_eps_cagr_3y(annual_series, bar_date=date(2024, 6, 1))
    assert cagr is not None
    assert cagr == pytest.approx((2.50 / 1.20) ** (1 / 3) - 1, rel=1e-6)


def test_annual_cagr_requires_all_positive(annual_series: list[IncomeStatement]) -> None:
    rows = list(annual_series)
    # Replace 2021 EPS with negative.
    rows[1] = IncomeStatement(
        symbol=rows[1].symbol,
        period_end=rows[1].period_end,
        accepted_date=rows[1].accepted_date,
        period=rows[1].period,
        calendar_year=rows[1].calendar_year,
        fiscal_year=rows[1].fiscal_year,
        eps=-0.10,
        eps_diluted=-0.10,
        revenue=None,
        net_income=None,
    )
    assert annual_eps_cagr_3y(rows, bar_date=date(2024, 6, 1)) is None


def test_ttm_yoy_basic(quarterly_series: list[IncomeStatement]) -> None:
    # As of 2024-06-01, last 4 accepted Q: 2023Q2..2024Q1 sum = 1.40+1.50+1.60+1.70=6.20
    # Prior 4: 2022Q2..2023Q1 sum = 1.05+1.10+1.20+1.30=4.65
    ttm = ttm_eps_yoy(quarterly_series, bar_date=date(2024, 6, 1))
    assert ttm is not None
    assert ttm == pytest.approx((6.20 - 4.65) / 4.65, rel=1e-6)


def test_latest_roe(annual_roe_series: list[KeyMetric]) -> None:
    # On 2023-01-01, latest period_end <= bar_date is 2022-12-31 (roe=0.25).
    assert latest_roe(annual_roe_series, bar_date=date(2023, 1, 1)) == pytest.approx(0.25)
    # On 2024-06-01, latest is 2023-12-31 (roe=0.28).
    assert latest_roe(annual_roe_series, bar_date=date(2024, 6, 1)) == pytest.approx(0.28)


def test_latest_roe_none_before_first(annual_roe_series: list[KeyMetric]) -> None:
    assert latest_roe(annual_roe_series, bar_date=date(2019, 1, 1)) is None


# -------------------- Hypothesis property tests --------------------


@st.composite
def income_series(draw: st.DrawFn) -> tuple[list[IncomeStatement], date]:
    """Random PIT-plausible quarterly EPS series + a random bar_date."""
    n = draw(st.integers(min_value=0, max_value=20))
    # Build n quarters back from a base period_end.
    base_year = draw(st.integers(min_value=2017, max_value=2024))
    rows: list[IncomeStatement] = []
    pe = date(base_year, 3, 31)
    for _ in range(n):
        eps = draw(st.floats(min_value=-5.0, max_value=10.0, allow_nan=False))
        # acceptedDate strictly after period_end (10..120 days lag).
        lag = draw(st.integers(min_value=10, max_value=120))
        accepted = datetime.combine(pe, datetime.min.time()).replace(tzinfo=UTC) + (
            timedelta(days=lag)
        )
        rows.append(
            IncomeStatement(
                symbol="X",
                period_end=pe,
                accepted_date=accepted,
                period=f"Q{((pe.month - 1) // 3) + 1}",
                calendar_year=pe.year,
                fiscal_year=pe.year,
                eps=eps,
                eps_diluted=eps,
                revenue=None,
                net_income=None,
            )
        )
        # Advance ~3 months.
        new_month = pe.month + 3
        new_year = pe.year + (new_month - 1) // 12
        new_month = ((new_month - 1) % 12) + 1
        pe = date(new_year, new_month, 28)
    bar_date_offset = draw(st.integers(min_value=-365, max_value=365 * 3))
    bar_date = date(base_year, 6, 1) + timedelta(days=bar_date_offset)
    return rows, bar_date


@given(income_series())
@settings(
    max_examples=200,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
def test_property_no_future_leak_quarterly_yoy(case: tuple[list[IncomeStatement], date]) -> None:
    """Property: removing all rows accepted after bar_date must not change YoY."""
    rows, bar_date = case
    yoy_full = quarterly_eps_yoy(rows, bar_date=bar_date)
    cutoff = datetime.combine(bar_date, datetime.max.time()).replace(tzinfo=UTC)
    censored = [r for r in rows if r.accepted_date is not None and r.accepted_date <= cutoff]
    yoy_censored = quarterly_eps_yoy(censored, bar_date=bar_date)
    # Either both None, or numerically equal (within float tolerance).
    if yoy_full is None or yoy_censored is None:
        assert yoy_full == yoy_censored
    else:
        assert yoy_full == pytest.approx(yoy_censored, rel=1e-9, abs=1e-12)


@given(income_series())
@settings(
    max_examples=100,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
def test_property_no_future_leak_ttm(case: tuple[list[IncomeStatement], date]) -> None:
    rows, bar_date = case
    ttm_full = ttm_eps_yoy(rows, bar_date=bar_date)
    cutoff = datetime.combine(bar_date, datetime.max.time()).replace(tzinfo=UTC)
    censored = [r for r in rows if r.accepted_date is not None and r.accepted_date <= cutoff]
    ttm_censored = ttm_eps_yoy(censored, bar_date=bar_date)
    if ttm_full is None or ttm_censored is None:
        assert ttm_full == ttm_censored
    else:
        assert ttm_full == pytest.approx(ttm_censored, rel=1e-9, abs=1e-12)


@given(income_series())
@settings(
    max_examples=100,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
def test_property_no_future_leak_annual_cagr(case: tuple[list[IncomeStatement], date]) -> None:
    rows, bar_date = case
    full = annual_eps_cagr_3y(rows, bar_date=bar_date, require_all_positive=False)
    cutoff = datetime.combine(bar_date, datetime.max.time()).replace(tzinfo=UTC)
    censored = [r for r in rows if r.accepted_date is not None and r.accepted_date <= cutoff]
    censored_res = annual_eps_cagr_3y(censored, bar_date=bar_date, require_all_positive=False)
    if full is None or censored_res is None:
        assert full == censored_res
    else:
        assert full == pytest.approx(censored_res, rel=1e-9, abs=1e-12)
