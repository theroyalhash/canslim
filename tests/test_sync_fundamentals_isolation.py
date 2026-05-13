"""Defensive tests for sync_fundamentals per-endpoint failure isolation.

PR12.1 contract: a 402 (Premium Query Parameter) on one endpoint must
NOT abort the other endpoints of the same symbol. This was a regression
risk after the FMP Starter inventory hotfix because previously a single
failing call inside `_sync_one_symbol` exited the whole symbol path.

We exercise `_sync_one_symbol` end-to-end against a pytest-httpx mock
that returns 200 for two endpoints and 402 for two others. The cache
must contain rows for the 200 endpoints and zero rows for the 402 ones.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pytest_httpx import HTTPXMock
from scripts.sync_fundamentals import _sync_one_symbol

from canslim.data.fmp_client import BASE_DEFAULT, FMPClient, FMPCredentials
from canslim.data.fundamentals_cache import (
    FundamentalsEndpoint,
    load,
)


def _creds() -> FMPCredentials:
    return FMPCredentials(api_key="K")


@pytest.mark.asyncio
async def test_402_on_one_endpoint_does_not_abort_others(
    httpx_mock: HTTPXMock, tmp_path: Path
) -> None:
    fetched_at = datetime(2024, 6, 1, tzinfo=UTC)

    # income-statement quarter -> 200
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/income-statement?symbol=AAPL&period=quarter&limit=40&apikey=K",
        json=[
            {
                "symbol": "AAPL",
                "date": "2024-03-31",
                "acceptedDate": "2024-05-02 18:00:00",
                "period": "Q1",
                "calendarYear": "2024",
                "fiscalYear": "2024",
                "eps": 2.20,
                "epsdiluted": 2.18,
                "revenue": 1.0,
                "netIncome": 1.0,
            }
        ],
    )

    # income-statement annual -> 200
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/income-statement?symbol=AAPL&period=annual&limit=10&apikey=K",
        json=[
            {
                "symbol": "AAPL",
                "date": "2023-12-31",
                "acceptedDate": "2024-03-01 18:00:00",
                "period": "FY",
                "calendarYear": "2023",
                "fiscalYear": "2023",
                "eps": 6.10,
                "epsdiluted": 6.08,
                "revenue": 1.0,
                "netIncome": 1.0,
            }
        ],
    )

    # key-metrics annual -> 402 (we simulate a forbidden surface even though
    # Starter actually returns 200 here; this is the defensive contract test).
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/key-metrics?symbol=AAPL&period=annual&limit=10&apikey=K",
        status_code=402,
        json={"message": "Premium Query Parameter"},
    )

    # ratios annual -> 200
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/ratios?symbol=AAPL&period=annual&limit=10&apikey=K",
        json=[
            {
                "symbol": "AAPL",
                "date": "2023-12-31",
                "period": "FY",
                "returnOnEquity": 0.30,
                "debtEquityRatio": 1.4,
                "grossMargin": 0.46,
            }
        ],
    )

    async with FMPClient(_creds(), rate_per_sec=0.0) as client:
        sym, added, errors = await _sync_one_symbol(client, tmp_path, "AAPL", fetched_at)

    assert sym == "AAPL"
    # Three endpoints succeeded with one row each.
    assert added == {
        FundamentalsEndpoint.INCOME_QUARTER.value: 1,
        FundamentalsEndpoint.INCOME_ANNUAL.value: 1,
        FundamentalsEndpoint.RATIOS_ANNUAL.value: 1,
    }
    # The 402 endpoint produced an error but did not abort the symbol.
    assert FundamentalsEndpoint.KEY_METRICS_ANNUAL.value in errors
    assert "402" in errors[FundamentalsEndpoint.KEY_METRICS_ANNUAL.value]

    # Parquet caches actually written for the three good endpoints.
    assert load(tmp_path, FundamentalsEndpoint.INCOME_QUARTER, "AAPL").height == 1
    assert load(tmp_path, FundamentalsEndpoint.INCOME_ANNUAL, "AAPL").height == 1
    assert load(tmp_path, FundamentalsEndpoint.RATIOS_ANNUAL, "AAPL").height == 1
    # And the failing endpoint's cache stays empty.
    assert load(tmp_path, FundamentalsEndpoint.KEY_METRICS_ANNUAL, "AAPL").height == 0
