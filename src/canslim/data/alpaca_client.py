"""Alpaca REST client — assets + daily bars.

Survivorship-free universe rule (v1 lesson + 2026 research):
  Alpaca /v2/assets does NOT expose an explicit delisting_date. To make the
  universe PIT-correct, we derive each inactive asset's last-tradable date
  from the *last bar* in its OHLCV history (see `derive_last_bar_date`).
  Eligibility at bar_date d:
    active                          -> always eligible
    inactive + last_bar_date >= d   -> eligible
    inactive + last_bar_date <  d   -> excluded (already delisted at d)

Rate limit: Alpaca = 200 req/min. We pair an asyncio semaphore (concurrency
cap) with retry-on-429 to stay within budget.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, Literal

import httpx

from canslim._http import (
    HTTP_FORBIDDEN,
    HTTP_NOT_FOUND,
    ConcurrencyLimiter,
    HTTPClientError,
    HTTPServerError,
    TokenBucketRateLimiter,
    request_with_retry,
)

# Alias so the call site reads naturally without changing the imported name.
HTTP_FORBIDDEN_SIP_STATUS = HTTP_FORBIDDEN

# Phase 2-5 default is paper per SPEC. Owner explicitly opts into live by
# setting ALPACA_TRADING_BASE=https://api.alpaca.markets (or passing
# trading_base= directly). Paper and live are separate APIs with separate
# keys; mixing them returns 401.
TRADING_BASE_PAPER = "https://paper-api.alpaca.markets"
TRADING_BASE_LIVE = "https://api.alpaca.markets"
TRADING_BASE_DEFAULT = TRADING_BASE_PAPER
DATA_BASE_DEFAULT = "https://data.alpaca.markets/v2"

# Alpaca data feed.
#   "sip" — consolidated SIP tape. Free for T-2 and older; needs Algo Trader
#           Plus ($99/mo) for T-0/T-1. Best for historical backtests.
#   "iex" — IEX exchange only. Free for all dates but ~5-10% of US volume.
#           Suitable for paper trading on free tier when same-day bars matter.
# Default keeps backtests reproducible; flip to "iex" via env when running
# live/paper on the free tier.
DataFeed = Literal["sip", "iex"]
DATA_FEED_SIP: DataFeed = "sip"
DATA_FEED_IEX: DataFeed = "iex"
DATA_FEED_DEFAULT: DataFeed = DATA_FEED_SIP

# Sentinel substring in Alpaca's 403 body when SIP is requested outside of the
# free-tier delay window. Used to give the operator a useful hint instead of a
# bare HTTPClientError.
_SIP_FORBIDDEN_HINT = "subscription does not permit"

# Alpaca rate limit: 200 req/min on free plans. Default to 3 req/sec.
DEFAULT_RATE_PER_SEC = 3.0
DEFAULT_BURST = 6

# Alpaca tags delisted/defunct/suspended tickers with an explicit suffix
# (e.g. AET_DELISTED). The data API and FMP /profile both refuse to query the
# tagged form; we strip it here so the rest of the system sees the original
# ticker. Idempotent on clean symbols. See issue #8.
_ALPACA_SYMBOL_TAG_RE = re.compile(r"_(DELISTED|DEFUNCT|SUSPENDED)$")


def normalise_alpaca_symbol(symbol: str) -> str:
    """Strip Alpaca's `_DELISTED` / `_DEFUNCT` / `_SUSPENDED` suffix if present.

    Idempotent: clean symbols pass through unchanged.
    """
    if not symbol:
        return symbol
    return _ALPACA_SYMBOL_TAG_RE.sub("", symbol)


AssetStatus = Literal["active", "inactive"]
Adjustment = Literal["raw", "split", "dividend", "all"]


@dataclass(frozen=True, slots=True)
class AlpacaCredentials:
    """API credentials + endpoint + data feed. Loaded from env, never VCS."""

    api_key: str
    secret_key: str
    trading_base: str = TRADING_BASE_DEFAULT
    data_base: str = DATA_BASE_DEFAULT
    data_feed: DataFeed = DATA_FEED_DEFAULT


@dataclass(frozen=True, slots=True)
class Asset:
    """An Alpaca asset record."""

    id: str
    symbol: str
    name: str
    exchange: str
    asset_class: str
    status: AssetStatus
    tradable: bool


@dataclass(frozen=True, slots=True)
class Bar:
    """A single OHLCV daily bar."""

    bar_date: date
    open: float
    high: float
    low: float
    close: float
    volume: int
    trade_count: int = 0
    vwap: float = 0.0


@dataclass(slots=True)
class BarsPage:
    """One page of `get_daily_bars` results."""

    symbol: str
    bars: list[Bar]
    next_page_token: str | None = None
    raw_meta: dict[str, Any] = field(default_factory=dict)


def _auth_headers(creds: AlpacaCredentials) -> dict[str, str]:
    return {
        "APCA-API-KEY-ID": creds.api_key,
        "APCA-API-SECRET-KEY": creds.secret_key,
    }


def _parse_bar(row: dict[str, Any]) -> Bar:
    # Alpaca bar timestamp is RFC3339; we want naive date.
    ts_raw = row["t"]
    ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00")).astimezone(UTC)
    return Bar(
        bar_date=ts.date(),
        open=float(row["o"]),
        high=float(row["h"]),
        low=float(row["l"]),
        close=float(row["c"]),
        volume=int(row["v"]),
        trade_count=int(row.get("n", 0)),
        vwap=float(row.get("vw", 0.0)),
    )


class AlpacaClient:
    """Async httpx client for Alpaca trading + data REST endpoints."""

    def __init__(
        self,
        creds: AlpacaCredentials,
        *,
        max_concurrent: int = 10,
        rate_per_sec: float = DEFAULT_RATE_PER_SEC,
        burst: int = DEFAULT_BURST,
        timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._creds = creds
        self._concurrency = ConcurrencyLimiter(max_concurrent)
        self._rate = TokenBucketRateLimiter(rate_per_sec=rate_per_sec, burst=burst)
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            headers=_auth_headers(creds),
            timeout=timeout,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> AlpacaClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------
    # Assets
    # ------------------------------------------------------------------

    async def list_assets(self, *, status: AssetStatus) -> list[Asset]:
        """List assets filtered by status (single page; assets fits in one call)."""
        url = f"{self._creds.trading_base}/v2/assets"
        params = {"status": status, "asset_class": "us_equity"}

        async def op() -> httpx.Response:
            async with self._rate, self._concurrency:
                return await self._client.get(url, params=params)

        resp = await request_with_retry(op)
        data = resp.json()
        if not isinstance(data, list):
            raise HTTPClientError(
                f"unexpected /v2/assets response shape: {type(data).__name__}",
                status_code=resp.status_code,
            )
        return [
            Asset(
                id=str(row["id"]),
                symbol=normalise_alpaca_symbol(str(row["symbol"])),
                name=str(row.get("name", "")),
                exchange=str(row.get("exchange", "")),
                asset_class=str(row.get("class", "us_equity")),
                status=status,
                tradable=bool(row.get("tradable", False)),
            )
            for row in data
        ]

    async def list_all_assets(self) -> list[Asset]:
        """List BOTH active and inactive. Survivorship-free baseline (v1 lesson)."""
        active = await self.list_assets(status="active")
        inactive = await self.list_assets(status="inactive")
        # Dedupe by (symbol, id) preferring active record.
        by_key: dict[tuple[str, str], Asset] = {}
        for a in active:
            by_key[(a.symbol, a.id)] = a
        for a in inactive:
            by_key.setdefault((a.symbol, a.id), a)
        return list(by_key.values())

    # ------------------------------------------------------------------
    # Bars
    # ------------------------------------------------------------------

    async def get_daily_bars_page(
        self,
        symbol: str,
        *,
        start: date,
        end: date,
        adjustment: Adjustment = "split",
        page_token: str | None = None,
        limit: int = 10_000,
    ) -> BarsPage:
        """Fetch one page of daily bars."""
        if start > end:
            raise ValueError(f"start={start} > end={end}")
        url = f"{self._creds.data_base}/stocks/{symbol}/bars"
        params: dict[str, str] = {
            "timeframe": "1Day",
            "start": start.isoformat(),
            "end": end.isoformat(),
            "adjustment": adjustment,
            "limit": str(limit),
            "feed": self._creds.data_feed,
        }
        if page_token:
            params["page_token"] = page_token

        async def op() -> httpx.Response:
            async with self._rate, self._concurrency:
                return await self._client.get(url, params=params)

        try:
            resp = await request_with_retry(op)
        except HTTPClientError as e:
            if e.status_code == HTTP_NOT_FOUND:
                return BarsPage(symbol=symbol, bars=[], next_page_token=None)
            if (
                e.status_code == HTTP_FORBIDDEN_SIP_STATUS
                and _SIP_FORBIDDEN_HINT in str(e).lower()
                and self._creds.data_feed == DATA_FEED_SIP
            ):
                raise HTTPClientError(
                    (
                        "Alpaca SIP feed not authorised for this window. "
                        "Either set ALPACA_DATA_FEED=iex (free, IEX-only), or "
                        "move --end before today (T-2 SIP is free), or "
                        "subscribe to Algo Trader Plus."
                    ),
                    status_code=e.status_code,
                ) from e
            raise
        data = resp.json()
        rows = data.get("bars") or []
        return BarsPage(
            symbol=symbol,
            bars=[_parse_bar(r) for r in rows],
            next_page_token=data.get("next_page_token"),
            raw_meta={k: v for k, v in data.items() if k not in {"bars"}},
        )

    async def get_daily_bars(
        self,
        symbol: str,
        *,
        start: date,
        end: date,
        adjustment: Adjustment = "split",
    ) -> list[Bar]:
        """Fetch all daily bars for [start, end], following pagination tokens."""
        out: list[Bar] = []
        token: str | None = None
        while True:
            page = await self.get_daily_bars_page(
                symbol,
                start=start,
                end=end,
                adjustment=adjustment,
                page_token=token,
            )
            out.extend(page.bars)
            token = page.next_page_token
            if not token:
                break
        return out


async def derive_last_bar_date(
    client: AlpacaClient,
    symbol: str,
    *,
    search_start: date,
    search_end: date,
) -> date | None:
    """Last available daily bar date for `symbol` in [search_start, search_end].

    Used to make survivorship-free universe work without an explicit delisting
    date in /v2/assets. None if no bars exist in the window.
    """
    bars = await client.get_daily_bars(symbol, start=search_start, end=search_end)
    if not bars:
        return None
    return max(b.bar_date for b in bars)


__all__ = [
    "DATA_FEED_DEFAULT",
    "DATA_FEED_IEX",
    "DATA_FEED_SIP",
    "AlpacaClient",
    "AlpacaCredentials",
    "Asset",
    "AssetStatus",
    "Bar",
    "BarsPage",
    "DataFeed",
    "HTTPClientError",
    "HTTPServerError",
    "derive_last_bar_date",
    "normalise_alpaca_symbol",
]
