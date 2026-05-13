"""Tests for FMPClient.key_metrics(quarter) + ratios(quarter) added in PR12."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from pytest_httpx import HTTPXMock

from canslim.data.fmp_client import BASE_DEFAULT, FMPClient, FMPCredentials


def _creds() -> FMPCredentials:
    return FMPCredentials(api_key="K")


@pytest.mark.asyncio
async def test_key_metrics_quarter_parses_acceptedDate_and_fields(  # noqa: N802
    httpx_mock: HTTPXMock,
) -> None:
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/key-metrics?symbol=AAPL&period=quarter&limit=40&apikey=K",
        json=[
            {
                "symbol": "AAPL",
                "date": "2024-03-31",
                "acceptedDate": "2024-05-02 18:00:00",
                "period": "Q1",
                "roe": 0.31,
                "debtToEquity": 1.5,
                "grossProfitMargin": 0.46,
                "operatingProfitMargin": 0.30,
                "netProfitMargin": 0.25,
                "returnOnAssets": 0.21,
                "currentRatio": 1.1,
            }
        ],
    )
    async with FMPClient(_creds(), rate_per_sec=0.0) as c:
        out = await c.key_metrics("AAPL", period="quarter")
    assert len(out) == 1
    row = out[0]
    assert row.period_end == date(2024, 3, 31)
    assert row.accepted_date == datetime(2024, 5, 2, 18, 0, tzinfo=UTC)
    assert row.roe == 0.31
    assert row.debt_to_equity == 1.5
    assert row.gross_profit_margin == 0.46
    assert row.operating_profit_margin == 0.30
    assert row.net_profit_margin == 0.25
    assert row.return_on_assets == 0.21
    assert row.current_ratio == 1.1


@pytest.mark.asyncio
async def test_ratios_quarter_parses_alt_field_names(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/ratios?symbol=AAPL&period=quarter&limit=40&apikey=K",
        json=[
            {
                "symbol": "AAPL",
                "date": "2024-03-31",
                "period": "Q1",
                "returnOnEquity": 0.30,
                "debtEquityRatio": 1.4,
                "grossMargin": 0.45,
                "operatingMargin": 0.29,
                "netMargin": 0.24,
            }
        ],
    )
    async with FMPClient(_creds(), rate_per_sec=0.0) as c:
        out = await c.ratios("AAPL", period="quarter")
    assert len(out) == 1
    row = out[0]
    # No acceptedDate in response -> accepted_date is None on the parsed object;
    # the cache layer will fall back to period_end + 45 days.
    assert row.accepted_date is None
    assert row.roe == 0.30
    assert row.debt_to_equity == 1.4
    assert row.gross_profit_margin == 0.45


@pytest.mark.asyncio
async def test_legacy_wrappers_still_work(httpx_mock: HTTPXMock) -> None:
    """key_metrics_annual and ratios_annual continue to call the same endpoints
    so PR2 callers (universe build, gates) keep working unchanged.
    """
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/key-metrics?symbol=AAPL&period=annual&limit=10&apikey=K",
        json=[{"symbol": "AAPL", "date": "2023-12-31", "period": "FY", "roe": 0.30}],
    )
    httpx_mock.add_response(
        method="GET",
        url=f"{BASE_DEFAULT}/ratios?symbol=AAPL&period=annual&limit=10&apikey=K",
        json=[{"symbol": "AAPL", "date": "2023-12-31", "period": "FY", "returnOnEquity": 0.32}],
    )
    async with FMPClient(_creds(), rate_per_sec=0.0) as c:
        km = await c.key_metrics_annual("AAPL")
        rt = await c.ratios_annual("AAPL")
    assert len(km) == 1 and km[0].roe == 0.30
    assert len(rt) == 1 and rt[0].roe == 0.32
