"""Alpaca client unit tests via pytest-httpx."""

from __future__ import annotations

from datetime import date

import httpx
import pytest
from pytest_httpx import HTTPXMock

from canslim._http import HTTPClientError
from canslim.data.alpaca_client import (
    DATA_BASE_DEFAULT,
    DATA_FEED_IEX,
    TRADING_BASE_DEFAULT,
    AlpacaClient,
    AlpacaCredentials,
    derive_last_bar_date,
)


def _creds() -> AlpacaCredentials:
    return AlpacaCredentials(api_key="K", secret_key="S")  # noqa: S106 (test stub)


@pytest.mark.asyncio
async def test_list_assets_active(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="GET",
        url=f"{TRADING_BASE_DEFAULT}/v2/assets?status=active&asset_class=us_equity",
        json=[
            {
                "id": "1",
                "symbol": "AAPL",
                "name": "Apple Inc.",
                "exchange": "NASDAQ",
                "class": "us_equity",
                "tradable": True,
            }
        ],
    )
    async with AlpacaClient(_creds()) as c:
        assets = await c.list_assets(status="active")
    assert len(assets) == 1
    assert assets[0].symbol == "AAPL"
    assert assets[0].status == "active"


@pytest.mark.asyncio
async def test_list_all_assets_merges_dedupes(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="GET",
        url=f"{TRADING_BASE_DEFAULT}/v2/assets?status=active&asset_class=us_equity",
        json=[
            {
                "id": "1",
                "symbol": "AAPL",
                "name": "Apple",
                "exchange": "NASDAQ",
                "class": "us_equity",
                "tradable": True,
            },
            {
                "id": "2",
                "symbol": "MSFT",
                "name": "Microsoft",
                "exchange": "NASDAQ",
                "class": "us_equity",
                "tradable": True,
            },
        ],
    )
    httpx_mock.add_response(
        method="GET",
        url=f"{TRADING_BASE_DEFAULT}/v2/assets?status=inactive&asset_class=us_equity",
        json=[
            {
                "id": "1",
                "symbol": "AAPL",
                "name": "Apple",
                "exchange": "NASDAQ",
                "class": "us_equity",
                "tradable": False,
            },  # duplicate id -> active wins
            {
                "id": "3",
                "symbol": "GONE",
                "name": "Delisted Co.",
                "exchange": "NYSE",
                "class": "us_equity",
                "tradable": False,
            },
        ],
    )
    async with AlpacaClient(_creds()) as c:
        merged = await c.list_all_assets()
    by_sym = {a.symbol: a for a in merged}
    assert {"AAPL", "MSFT", "GONE"} == set(by_sym)
    assert by_sym["AAPL"].status == "active"
    assert by_sym["GONE"].status == "inactive"


@pytest.mark.asyncio
async def test_get_bars_pagination(httpx_mock: HTTPXMock) -> None:
    base = f"{DATA_BASE_DEFAULT}/stocks/AAPL/bars"
    httpx_mock.add_response(
        method="GET",
        url=httpx.URL(
            base,
            params={
                "timeframe": "1Day",
                "start": "2024-01-01",
                "end": "2024-01-31",
                "adjustment": "split",
                "limit": "10000",
                "feed": "sip",
            },
        ),
        json={
            "bars": [
                {"t": "2024-01-02T00:00:00Z", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 100},
                {"t": "2024-01-03T00:00:00Z", "o": 1.5, "h": 2.5, "l": 1, "c": 2.0, "v": 200},
            ],
            "next_page_token": "TOKEN_X",
        },
    )
    httpx_mock.add_response(
        method="GET",
        url=httpx.URL(
            base,
            params={
                "timeframe": "1Day",
                "start": "2024-01-01",
                "end": "2024-01-31",
                "adjustment": "split",
                "limit": "10000",
                "feed": "sip",
                "page_token": "TOKEN_X",
            },
        ),
        json={
            "bars": [
                {"t": "2024-01-04T00:00:00Z", "o": 2.0, "h": 3.0, "l": 1.8, "c": 2.5, "v": 300},
            ],
            "next_page_token": None,
        },
    )
    async with AlpacaClient(_creds()) as c:
        bars = await c.get_daily_bars("AAPL", start=date(2024, 1, 1), end=date(2024, 1, 31))
    assert [b.bar_date for b in bars] == [
        date(2024, 1, 2),
        date(2024, 1, 3),
        date(2024, 1, 4),
    ]


@pytest.mark.asyncio
async def test_get_bars_404_returns_empty(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="GET",
        url=httpx.URL(
            f"{DATA_BASE_DEFAULT}/stocks/ZZZZ/bars",
            params={
                "timeframe": "1Day",
                "start": "2024-01-01",
                "end": "2024-01-05",
                "adjustment": "split",
                "limit": "10000",
                "feed": "sip",
            },
        ),
        status_code=404,
        json={"message": "asset not found"},
    )
    async with AlpacaClient(_creds()) as c:
        page = await c.get_daily_bars_page("ZZZZ", start=date(2024, 1, 1), end=date(2024, 1, 5))
    assert page.bars == []


@pytest.mark.asyncio
async def test_feed_iex_sent_in_params(httpx_mock: HTTPXMock) -> None:
    """Issue #7: when AlpacaCredentials.data_feed=iex, the URL params carry
    feed=iex (not the hardcoded sip).
    """
    base = f"{DATA_BASE_DEFAULT}/stocks/AAPL/bars"
    httpx_mock.add_response(
        method="GET",
        url=httpx.URL(
            base,
            params={
                "timeframe": "1Day",
                "start": "2024-01-01",
                "end": "2024-01-31",
                "adjustment": "split",
                "limit": "10000",
                "feed": "iex",
            },
        ),
        json={"bars": [], "next_page_token": None},
    )
    creds = AlpacaCredentials(
        api_key="K",
        secret_key="S",  # noqa: S106 (test stub)
        data_feed=DATA_FEED_IEX,  # already typed as DataFeed in module
    )
    async with AlpacaClient(creds, rate_per_sec=0.0) as c:
        bars = await c.get_daily_bars("AAPL", start=date(2024, 1, 1), end=date(2024, 1, 31))
    assert bars == []


@pytest.mark.asyncio
async def test_sip_403_yields_actionable_message(httpx_mock: HTTPXMock) -> None:
    """Issue #7: when SIP returns 403 with 'subscription does not permit',
    we surface a friendly hint mentioning the IEX / Algo Trader Plus options
    instead of the raw error text.
    """
    base = f"{DATA_BASE_DEFAULT}/stocks/AAPL/bars"
    httpx_mock.add_response(
        method="GET",
        url=httpx.URL(
            base,
            params={
                "timeframe": "1Day",
                "start": "2026-05-12",
                "end": "2026-05-12",
                "adjustment": "split",
                "limit": "10000",
                "feed": "sip",
            },
        ),
        status_code=403,
        json={"message": "subscription does not permit querying recent SIP data"},
    )
    async with AlpacaClient(_creds()) as c:
        with pytest.raises(HTTPClientError) as exc:
            await c.get_daily_bars_page("AAPL", start=date(2026, 5, 12), end=date(2026, 5, 12))
    msg = str(exc.value).lower()
    assert "sip" in msg
    assert "iex" in msg
    assert "algo trader plus" in msg
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_unauthorized_raises_client_error(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="GET",
        url=f"{TRADING_BASE_DEFAULT}/v2/assets?status=active&asset_class=us_equity",
        status_code=401,
        json={"message": "unauthorized"},
    )
    async with AlpacaClient(_creds()) as c:
        with pytest.raises(HTTPClientError):
            await c.list_assets(status="active")


@pytest.mark.asyncio
async def test_list_assets_strips_delisted_suffix(httpx_mock: HTTPXMock) -> None:
    """Issue #8 / Bug 11: `_DELISTED` suffix must be stripped at the client level
    so callers never see the tagged form (sync_bars / FMP would 400 / 404 on it).
    """
    httpx_mock.add_response(
        method="GET",
        url=f"{TRADING_BASE_DEFAULT}/v2/assets?status=inactive&asset_class=us_equity",
        json=[
            {
                "id": "a",
                "symbol": "AET_DELISTED",
                "name": "Aetna Inc.",
                "exchange": "NYSE",
                "class": "us_equity",
                "tradable": False,
            },
            {
                "id": "b",
                "symbol": "AFSI_DEFUNCT",
                "name": "AmTrust Financial",
                "exchange": "NASDAQ",
                "class": "us_equity",
                "tradable": False,
            },
        ],
    )
    async with AlpacaClient(_creds()) as c:
        assets = await c.list_assets(status="inactive")
    by_sym = {a.symbol: a for a in assets}
    assert set(by_sym) == {"AET", "AFSI"}


@pytest.mark.asyncio
async def test_derive_last_bar_date(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="GET",
        url=httpx.URL(
            f"{DATA_BASE_DEFAULT}/stocks/GONE/bars",
            params={
                "timeframe": "1Day",
                "start": "2015-01-01",
                "end": "2026-01-01",
                "adjustment": "split",
                "limit": "10000",
                "feed": "sip",
            },
        ),
        json={
            "bars": [
                {"t": "2019-03-12T00:00:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
                {"t": "2020-08-04T00:00:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
            ],
            "next_page_token": None,
        },
    )
    async with AlpacaClient(_creds()) as c:
        last = await derive_last_bar_date(
            c, "GONE", search_start=date(2015, 1, 1), search_end=date(2026, 1, 1)
        )
    assert last == date(2020, 8, 4)
