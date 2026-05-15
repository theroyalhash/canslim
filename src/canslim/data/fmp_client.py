"""FMP /stable client — income-statement, key-metrics, earnings-calendar, profile.

ALL calls are cache-first; never hot-path realtime per SPEC.

PIT anchor (v1 lesson):
  - `acceptedDate`  = SEC submission timestamp -> THIS is the PIT anchor
  - `fillingDate`   = filing date (day precision)         -- NOT used
  - `date` / period = fiscal period end                    -- NOT used as PIT
  Using period-end leaks ~0.4 Calmar in v1. Hard-baked rule.

Endpoints used:
  /stable/income-statement?symbol=X&period={quarter|annual}&limit=N
  /stable/key-metrics?symbol=X&period=annual&limit=N
  /stable/ratios?symbol=X&period=annual&limit=N        (fallback when roe null)
  /stable/earnings-calendar?from=...&to=...            (max 3-month window)
  /stable/profile?symbol=X
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

import httpx

from canslim._http import (
    HTTP_FORBIDDEN,
    HTTP_NOT_FOUND,
    ConcurrencyLimiter,
    HTTPClientError,
    TokenBucketRateLimiter,
    request_with_retry,
)

BASE_DEFAULT = "https://financialmodelingprep.com/stable"

# Sentinel for sorting None accepted_date values to the front of a list.
_MIN_DATETIME = datetime.min.replace(tzinfo=UTC)

# FMP Starter plan: 300 req/min. Defaults below are 80% of cap.
# Override via env in scripts (FMP_RATE_PER_SEC, FMP_BURST).
DEFAULT_RATE_PER_SEC = 4.0
DEFAULT_BURST = 8

Period = Literal["quarter", "annual"]


@dataclass(frozen=True, slots=True)
class FMPCredentials:
    """FMP API credentials."""

    api_key: str
    base_url: str = BASE_DEFAULT


@dataclass(frozen=True, slots=True)
class IncomeStatement:
    """A normalised income-statement row.

    `accepted_date` is the PIT anchor. `None` means "FMP did not provide a
    trustworthy `acceptedDate`" — the cache layer applies the
    `period_end + 45 days` fallback via `_pit_anchor` and marks the row
    `pit_estimated=True`. See `_parse_income` for the exact guards.
    `period_end` is the fiscal period end (FMP `date` field).
    """

    symbol: str
    period_end: date  # `date` in FMP
    accepted_date: datetime | None  # `acceptedDate` in FMP; None -> fallback
    period: str  # "Q1" | "Q2" | "Q3" | "Q4" | "FY"
    calendar_year: int | None
    fiscal_year: int | None
    eps: float | None
    eps_diluted: float | None
    revenue: float | None
    net_income: float | None


@dataclass(frozen=True, slots=True)
class KeyMetric:
    """A normalised key-metrics / ratios row.

    Covers fields from both /stable/key-metrics and /stable/ratios; an
    individual endpoint usually fills a subset and leaves the rest None.
    `accepted_date` is the PIT anchor when present; otherwise the caller
    must fall back to `period_end + filing_lag` and mark `pit_estimated=True`.
    """

    symbol: str
    period_end: date
    period: str
    roe: float | None
    accepted_date: datetime | None = None
    debt_to_equity: float | None = None
    current_ratio: float | None = None
    gross_profit_margin: float | None = None
    operating_profit_margin: float | None = None
    net_profit_margin: float | None = None
    return_on_assets: float | None = None


@dataclass(frozen=True, slots=True)
class EarningsEvent:
    """A scheduled earnings event."""

    symbol: str
    event_date: date


@dataclass(frozen=True, slots=True)
class CompanyProfile:
    """Subset of /stable/profile fields used by universe + L-gate."""

    symbol: str
    market_cap: float | None
    sector: str | None
    industry: str | None
    ipo_date: date | None
    is_actively_trading: bool
    is_etf: bool
    is_adr: bool
    security_type: str | None = None  # FMP `securityType` if present (Bug 6)


def _parse_accepted_date(raw: str) -> datetime:
    """Parse `acceptedDate`. Common formats: 'YYYY-MM-DD HH:MM:SS' or ISO."""
    s = raw.strip()
    # Try canonical FMP format first.
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    # Last resort: ISO with timezone.
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _opt_float(row: dict[str, Any], *keys: str) -> float | None:
    for k in keys:
        v = row.get(k)
        if v is None:
            continue
        if isinstance(v, int | float):
            return float(v)
        if isinstance(v, str) and v.strip():
            try:
                return float(v)
            except ValueError:
                continue
    return None


def _opt_date(value: Any) -> date | None:
    if not value:
        return None
    if isinstance(value, date):
        return value
    s = str(value)
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _accepted_date_or_none(raw_accepted: Any, period_end: date) -> datetime | None:
    """Return a trustworthy parsed `acceptedDate`, or `None` if FMP shipped garbage.

    FMP regularly emits the following non-credible patterns for delisted /
    foreign / cash-fund symbols (see issue #26):

      - acceptedDate missing, `null`, or empty string
      - acceptedDate parses but `accepted.date() <= period_end` (filing
        cannot precede the period it reports on)

    Treating any of these as a PIT anchor leaks future information. Returning
    None routes the row through the cache fallback (`period_end + 45 days`
    with `pit_estimated=True`).
    """
    if raw_accepted is None:
        return None
    s = str(raw_accepted).strip()
    if not s:
        return None
    try:
        parsed = _parse_accepted_date(s)
    except (ValueError, TypeError):
        return None
    if parsed.date() <= period_end:
        return None
    return parsed


def _parse_income(row: dict[str, Any]) -> IncomeStatement | None:
    """Parse one FMP income-statement row.

    Returns None when essential identifiers (`symbol`, `date`) are missing.
    `acceptedDate` is filtered through `_accepted_date_or_none`; an absent /
    null / impossible value is recorded as `accepted_date=None` so the
    cache fallback fires downstream (does NOT drop the row — we want the
    financial data, just need a safe PIT anchor).
    """
    symbol = row.get("symbol")
    raw_date = row.get("date")
    if not symbol or not raw_date:
        return None
    try:
        period_end = date.fromisoformat(str(raw_date)[:10])
    except ValueError:
        return None
    accepted = _accepted_date_or_none(row.get("acceptedDate"), period_end)
    return IncomeStatement(
        symbol=str(symbol),
        period_end=period_end,
        accepted_date=accepted,
        period=str(row.get("period", "")),
        calendar_year=int(row["calendarYear"]) if row.get("calendarYear") else None,
        fiscal_year=int(row["fiscalYear"]) if row.get("fiscalYear") else None,
        eps=_opt_float(row, "eps"),
        eps_diluted=_opt_float(row, "epsdiluted", "epsDiluted"),
        revenue=_opt_float(row, "revenue"),
        net_income=_opt_float(row, "netIncome"),
    )


def _parse_key_metric(row: dict[str, Any]) -> KeyMetric:
    """Parse one FMP key-metrics / ratios row.

    `acceptedDate` runs through the same guard as `_parse_income` so a
    bogus FMP value (e.g. midnight America/New_York on the period_end day)
    does not become a PIT anchor. None routes through the cache fallback.
    """
    raw_date = row.get("date")
    period_end = (
        date.fromisoformat(str(raw_date)[:10])
        if raw_date and isinstance(raw_date, str | date)
        else None
    )
    accepted = (
        _accepted_date_or_none(row.get("acceptedDate"), period_end)
        if period_end is not None
        else None
    )
    return KeyMetric(
        symbol=str(row["symbol"]),
        period_end=date.fromisoformat(str(row["date"])[:10]),
        period=str(row.get("period", "")),
        roe=_opt_float(row, "roe", "returnOnEquity"),
        accepted_date=accepted,
        debt_to_equity=_opt_float(row, "debtToEquity", "debtEquityRatio"),
        current_ratio=_opt_float(row, "currentRatio"),
        gross_profit_margin=_opt_float(row, "grossProfitMargin", "grossMargin"),
        operating_profit_margin=_opt_float(row, "operatingProfitMargin", "operatingMargin"),
        net_profit_margin=_opt_float(row, "netProfitMargin", "netMargin"),
        return_on_assets=_opt_float(row, "returnOnAssets", "roa"),
    )


def _parse_earnings(row: dict[str, Any]) -> EarningsEvent | None:
    sym = row.get("symbol")
    d_raw = row.get("date")
    if not sym or not d_raw:
        return None
    d = _opt_date(d_raw)
    if d is None:
        return None
    return EarningsEvent(symbol=str(sym), event_date=d)


def _parse_profile(row: dict[str, Any]) -> CompanyProfile:
    security_type = row.get("securityType") or row.get("assetSubType")
    return CompanyProfile(
        symbol=str(row["symbol"]),
        market_cap=_opt_float(row, "marketCap", "mktCap"),
        sector=row.get("sector"),
        industry=row.get("industry"),
        ipo_date=_opt_date(row.get("ipoDate")),
        is_actively_trading=bool(row.get("isActivelyTrading", True)),
        is_etf=bool(row.get("isEtf", False)),
        is_adr=bool(row.get("isAdr", False)),
        security_type=str(security_type) if security_type else None,
    )


class FMPClient:
    """Async httpx client for FMP /stable endpoints.

    Stacks two guards (Bug 3 fix):
      - ConcurrencyLimiter bounds simultaneous in-flight requests.
      - TokenBucketRateLimiter bounds sustained requests-per-second so we stay
        under the FMP plan limit even at high concurrency.
    """

    def __init__(
        self,
        creds: FMPCredentials,
        *,
        max_concurrent: int = 5,
        rate_per_sec: float = DEFAULT_RATE_PER_SEC,
        burst: int = DEFAULT_BURST,
        timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._creds = creds
        self._concurrency = ConcurrencyLimiter(max_concurrent)
        self._rate = TokenBucketRateLimiter(rate_per_sec=rate_per_sec, burst=burst)
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> FMPClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def _get_json(self, path: str, params: dict[str, str]) -> Any:
        params_with_key = {**params, "apikey": self._creds.api_key}
        url = f"{self._creds.base_url}/{path.lstrip('/')}"

        async def op() -> httpx.Response:
            async with self._rate, self._concurrency:
                return await self._client.get(url, params=params_with_key)

        try:
            resp = await request_with_retry(op)
        except HTTPClientError as e:
            if e.status_code in {HTTP_FORBIDDEN, HTTP_NOT_FOUND}:
                # FMP serves "no data" for unsupported symbols/periods this way.
                return []
            raise
        return resp.json()

    # ------------------------------------------------------------------
    # Income statement
    # ------------------------------------------------------------------

    async def income_statement(
        self,
        symbol: str,
        *,
        period: Period,
        limit: int = 40,
    ) -> list[IncomeStatement]:
        """Return rows sorted by `accepted_date` ascending (oldest first)."""
        raw = await self._get_json(
            "income-statement",
            {"symbol": symbol, "period": period, "limit": str(limit)},
        )
        if not isinstance(raw, list):
            return []
        parsed: list[IncomeStatement] = []
        for row in raw:
            if not isinstance(row, dict):
                continue
            stmt = _parse_income(row)
            if stmt is None:
                continue
            parsed.append(stmt)
        # accepted_date may be None for rows where FMP shipped a non-credible
        # value; sort those first so the cache fallback runs deterministically.
        parsed.sort(key=lambda r: (r.accepted_date is not None, r.accepted_date or _MIN_DATETIME))
        return parsed

    # ------------------------------------------------------------------
    # Key metrics + ratios fallback
    # ------------------------------------------------------------------

    async def key_metrics(
        self,
        symbol: str,
        *,
        period: Period,
        limit: int = 40,
    ) -> list[KeyMetric]:
        """Key metrics for `symbol`, quarter or annual. Sorted by `period_end`."""
        raw = await self._get_json(
            "key-metrics",
            {"symbol": symbol, "period": period, "limit": str(limit)},
        )
        if not isinstance(raw, list):
            return []
        out = [_parse_key_metric(r) for r in raw if isinstance(r, dict)]
        out.sort(key=lambda r: r.period_end)
        return out

    async def ratios(
        self,
        symbol: str,
        *,
        period: Period,
        limit: int = 40,
    ) -> list[KeyMetric]:
        """Ratios endpoint for `symbol`. Sorted by `period_end`."""
        raw = await self._get_json(
            "ratios",
            {"symbol": symbol, "period": period, "limit": str(limit)},
        )
        if not isinstance(raw, list):
            return []
        out = [_parse_key_metric(r) for r in raw if isinstance(r, dict)]
        out.sort(key=lambda r: r.period_end)
        return out

    # Backward-compat thin wrappers used by PR2 callers.
    async def key_metrics_annual(self, symbol: str, *, limit: int = 10) -> list[KeyMetric]:
        return await self.key_metrics(symbol, period="annual", limit=limit)

    async def ratios_annual(self, symbol: str, *, limit: int = 10) -> list[KeyMetric]:
        return await self.ratios(symbol, period="annual", limit=limit)

    async def annual_roe_series(
        self,
        symbol: str,
        *,
        limit: int = 10,
    ) -> list[KeyMetric]:
        """ROE merged from key-metrics with ratios fallback (per SPEC)."""
        primary = await self.key_metrics_annual(symbol, limit=limit)
        missing = [m for m in primary if m.roe is None]
        if not missing:
            return primary
        backup = await self.ratios_annual(symbol, limit=limit)
        backup_by_period = {m.period_end: m for m in backup}
        return [
            m
            if m.roe is not None
            else KeyMetric(
                symbol=m.symbol,
                period_end=m.period_end,
                period=m.period,
                roe=(backup_by_period.get(m.period_end) or m).roe,
            )
            for m in primary
        ]

    # ------------------------------------------------------------------
    # Earnings calendar (3-month batching)
    # ------------------------------------------------------------------

    async def earnings_calendar(
        self,
        *,
        start: date,
        end: date,
    ) -> list[EarningsEvent]:
        """Earnings calendar across [start, end], auto-batched into 3-month windows."""
        if start > end:
            raise ValueError(f"start={start} > end={end}")
        out: list[EarningsEvent] = []
        cur = start
        # FMP caps the window at ~3 months per request.
        batch = timedelta(days=85)
        while cur <= end:
            batch_end = min(cur + batch, end)
            raw = await self._get_json(
                "earnings-calendar",
                {"from": cur.isoformat(), "to": batch_end.isoformat()},
            )
            if isinstance(raw, list):
                for row in raw:
                    if isinstance(row, dict):
                        ev = _parse_earnings(row)
                        if ev is not None:
                            out.append(ev)
            cur = batch_end + timedelta(days=1)
        # Stable, dedup by (symbol, event_date).
        seen: set[tuple[str, date]] = set()
        unique: list[EarningsEvent] = []
        for ev in out:
            key = (ev.symbol, ev.event_date)
            if key in seen:
                continue
            seen.add(key)
            unique.append(ev)
        unique.sort(key=lambda e: (e.event_date, e.symbol))
        return unique

    # ------------------------------------------------------------------
    # Profile
    # ------------------------------------------------------------------

    async def profile(self, symbol: str) -> CompanyProfile | None:
        """Fetch /stable/profile for `symbol` with a `.` -> `-` fallback.

        FMP normalises some class-share tickers as `BF-A` / `MOG-A` instead of
        the SIP-canonical `BF.A` / `MOG.A`. When the dotted form returns an
        empty payload we transparently retry the dashed form (issue #6).
        """
        raw = await self._get_json("profile", {"symbol": symbol})
        if isinstance(raw, list) and raw and isinstance(raw[0], dict):
            return _parse_profile(raw[0])
        # Empty response. Try dot -> dash variant once for class shares.
        if "." in symbol:
            alt = symbol.replace(".", "-")
            raw_alt = await self._get_json("profile", {"symbol": alt})
            if isinstance(raw_alt, list) and raw_alt and isinstance(raw_alt[0], dict):
                parsed = _parse_profile(raw_alt[0])
                # Pin the symbol back to the canonical form we asked for.
                return CompanyProfile(
                    symbol=symbol,
                    market_cap=parsed.market_cap,
                    sector=parsed.sector,
                    industry=parsed.industry,
                    ipo_date=parsed.ipo_date,
                    is_actively_trading=parsed.is_actively_trading,
                    is_etf=parsed.is_etf,
                    is_adr=parsed.is_adr,
                    security_type=parsed.security_type,
                )
        return None


__all__ = [
    "CompanyProfile",
    "EarningsEvent",
    "FMPClient",
    "FMPCredentials",
    "IncomeStatement",
    "KeyMetric",
    "Period",
]
