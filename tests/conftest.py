"""Shared pytest fixtures."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from canslim.data.fmp_client import IncomeStatement, KeyMetric


@pytest.fixture
def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _income(
    symbol: str,
    period_end: date,
    accepted_date: datetime,
    eps: float,
    period: str = "Q1",
) -> IncomeStatement:
    return IncomeStatement(
        symbol=symbol,
        period_end=period_end,
        accepted_date=accepted_date,
        period=period,
        calendar_year=period_end.year,
        fiscal_year=period_end.year,
        eps=eps,
        eps_diluted=eps,
        revenue=None,
        net_income=None,
    )


@pytest.fixture
def quarterly_series() -> list[IncomeStatement]:
    """AAPL-like quarterly EPS series with realistic accepted-date lag (~30 days)."""
    rows: list[IncomeStatement] = []
    eps_path = [
        (date(2022, 3, 31), 1.00),
        (date(2022, 6, 30), 1.05),
        (date(2022, 9, 30), 1.10),
        (date(2022, 12, 31), 1.20),
        (date(2023, 3, 31), 1.30),  # YoY +30%
        (date(2023, 6, 30), 1.40),  # YoY +33%
        (date(2023, 9, 30), 1.50),  # YoY +36%
        (date(2023, 12, 31), 1.60),  # YoY +33%
        (date(2024, 3, 31), 1.70),  # YoY +31%
    ]
    for pe, eps in eps_path:
        # acceptedDate ~ 30 days after period_end (close to real SEC filings).
        accepted = datetime.combine(pe, datetime.min.time()).replace(tzinfo=UTC)
        accepted = accepted.replace(day=min(28, accepted.day)) + (
            datetime(2000, 2, 1) - datetime(2000, 1, 1)
        )
        rows.append(_income("AAPL", pe, accepted, eps, period=f"Q{((pe.month - 1) // 3) + 1}"))
    return rows


@pytest.fixture
def annual_series() -> list[IncomeStatement]:
    """5 annual rows with steady growth, accepted ~60 days after FY end."""
    rows: list[IncomeStatement] = []
    eps_path = [
        (date(2019, 12, 31), 1.00),
        (date(2020, 12, 31), 1.20),
        (date(2021, 12, 31), 1.50),
        (date(2022, 12, 31), 1.95),
        (date(2023, 12, 31), 2.50),  # 3y CAGR from 2020: (2.50/1.20)^(1/3)-1 = ~27.7%
    ]
    for pe, eps in eps_path:
        accepted = datetime(pe.year + 1, 3, 1, tzinfo=UTC)
        rows.append(_income("AAPL", pe, accepted, eps, period="FY"))
    return rows


@pytest.fixture
def annual_roe_series() -> list[KeyMetric]:
    rows: list[KeyMetric] = []
    for y, roe in [
        (2020, 0.20),
        (2021, 0.22),
        (2022, 0.25),
        (2023, 0.28),
    ]:
        rows.append(KeyMetric(symbol="AAPL", period_end=date(y, 12, 31), period="FY", roe=roe))
    return rows
