"""FMP /stable client unit tests via pytest-httpx."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from pytest_httpx import HTTPXMock

from canslim.data.fmp_client import BASE_DEFAULT, FMPClient, FMPCredentials


def _creds() -> FMPCredentials:
    return FMPCredentials(api_key="K")


@pytest.mark.asyncio
async def test_income_statement_parses_accepted_date(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/income-statement?symbol=AAPL&period=quarter&limit=40&apikey=K",
        json=[
            {
                "symbol": "AAPL",
                "date": "2023-12-31",
                "acceptedDate": "2024-02-02 18:00:00",
                "period": "Q1",
                "calendarYear": "2024",
                "fiscalYear": "2024",
                "eps": 2.20,
                "epsdiluted": 2.18,
                "revenue": 1.0,
                "netIncome": 1.0,
            },
            {
                "symbol": "AAPL",
                "date": "2023-09-30",
                "acceptedDate": "2023-11-02 17:55:00",
                "period": "Q4",
                "calendarYear": "2023",
                "fiscalYear": "2023",
                "eps": 1.46,
                "epsdiluted": 1.46,
                "revenue": 1.0,
                "netIncome": 1.0,
            },
        ],
    )
    async with FMPClient(_creds()) as c:
        rows = await c.income_statement("AAPL", period="quarter")
    # Sorted ascending by accepted_date.
    assert [r.accepted_date for r in rows] == [
        datetime(2023, 11, 2, 17, 55, tzinfo=UTC),
        datetime(2024, 2, 2, 18, 0, tzinfo=UTC),
    ]
    assert rows[-1].eps_diluted == 2.18


@pytest.mark.asyncio
async def test_annual_roe_falls_back_to_ratios(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/key-metrics?symbol=AAPL&period=annual&limit=10&apikey=K",
        json=[
            {"symbol": "AAPL", "date": "2022-12-31", "period": "FY", "roe": None},
            {"symbol": "AAPL", "date": "2023-12-31", "period": "FY", "roe": 0.30},
        ],
    )
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/ratios?symbol=AAPL&period=annual&limit=10&apikey=K",
        json=[
            {"symbol": "AAPL", "date": "2022-12-31", "period": "FY", "returnOnEquity": 0.25},
            {"symbol": "AAPL", "date": "2023-12-31", "period": "FY", "returnOnEquity": 0.32},
        ],
    )
    async with FMPClient(_creds()) as c:
        merged = await c.annual_roe_series("AAPL")
    by_year = {m.period_end.year: m.roe for m in merged}
    assert by_year[2022] == 0.25  # filled from ratios
    assert by_year[2023] == 0.30  # primary preserved


@pytest.mark.asyncio
async def test_earnings_calendar_batches_3_months(httpx_mock: HTTPXMock) -> None:
    # Window 6 months -> 3 batches of ~85 days.
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/earnings-calendar?from=2024-01-01&to=2024-03-26&apikey=K",
        json=[{"symbol": "AAPL", "date": "2024-02-01"}],
    )
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/earnings-calendar?from=2024-03-27&to=2024-06-20&apikey=K",
        json=[{"symbol": "AAPL", "date": "2024-05-02"}],
    )
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/earnings-calendar?from=2024-06-21&to=2024-06-30&apikey=K",
        json=[],
    )
    async with FMPClient(_creds()) as c:
        events = await c.earnings_calendar(start=date(2024, 1, 1), end=date(2024, 6, 30))
    assert [e.event_date for e in events] == [date(2024, 2, 1), date(2024, 5, 2)]


@pytest.mark.asyncio
async def test_profile_dot_to_dash_fallback(httpx_mock: HTTPXMock) -> None:
    """Issue #6: FMP returns empty for `BF.A` but data for `BF-A`. The client
    transparently retries the dashed form and pins the canonical symbol back.
    """
    # Dotted form returns empty list.
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/profile?symbol=BF.A&apikey=K",
        json=[],
    )
    # Dashed form returns the profile.
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/profile?symbol=BF-A&apikey=K",
        json=[
            {
                "symbol": "BF-A",
                "marketCap": 10_000_000_000,
                "sector": "Consumer Defensive",
                "industry": "Beverages - Wineries & Distilleries",
                "ipoDate": "1973-08-31",
                "isActivelyTrading": True,
                "isEtf": False,
                "isAdr": False,
            }
        ],
    )
    async with FMPClient(_creds(), rate_per_sec=0.0) as c:
        prof = await c.profile("BF.A")
    assert prof is not None
    # Pinned back to the canonical form we asked for.
    assert prof.symbol == "BF.A"
    assert prof.market_cap == 10_000_000_000


@pytest.mark.asyncio
async def test_profile_both_forms_empty_returns_none(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/profile?symbol=ZZZ.X&apikey=K",
        json=[],
    )
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/profile?symbol=ZZZ-X&apikey=K",
        json=[],
    )
    async with FMPClient(_creds(), rate_per_sec=0.0) as c:
        prof = await c.profile("ZZZ.X")
    assert prof is None


@pytest.mark.asyncio
async def test_profile_no_dot_no_fallback(httpx_mock: HTTPXMock) -> None:
    # AAPL has no dot, so no fallback is attempted; one request, one None.
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/profile?symbol=AAPL&apikey=K",
        json=[],
    )
    async with FMPClient(_creds(), rate_per_sec=0.0) as c:
        prof = await c.profile("AAPL")
    assert prof is None


@pytest.mark.asyncio
async def test_profile(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/profile?symbol=AAPL&apikey=K",
        json=[
            {
                "symbol": "AAPL",
                "marketCap": 3_000_000_000_000,
                "sector": "Technology",
                "industry": "Consumer Electronics",
                "ipoDate": "1980-12-12",
                "isActivelyTrading": True,
                "isEtf": False,
                "isAdr": False,
            }
        ],
    )
    async with FMPClient(_creds()) as c:
        prof = await c.profile("AAPL")
    assert prof is not None
    assert prof.market_cap == 3_000_000_000_000
    assert prof.sector == "Technology"
    assert prof.ipo_date == date(1980, 12, 12)
