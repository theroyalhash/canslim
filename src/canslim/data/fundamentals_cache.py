"""Per-endpoint parquet cache for FMP fundamentals (PR12).

Each FMP endpoint gets its own parquet directory keyed by ticker. We do
NOT denormalise into a single per-symbol parquet because:

  - The three sources (income-statement, key-metrics, ratios) carry
    independent `acceptedDate` values. Collapsing them into one row would
    either pick a single PIT timestamp (silent look-ahead on the slower
    fields) or sprout per-column timestamps (ugly schema; filter mistakes
    creep in easily).
  - Restatements emit a new row in only one endpoint; denormalised joins
    would duplicate the other endpoints' data.
  - Schema evolution: a new endpoint means a new directory, no migration.

Layout (under `cache_dir`, default `data/`):

    data/fundamentals/income_quarter/{SYMBOL}.parquet
    data/fundamentals/income_annual/{SYMBOL}.parquet
    data/fundamentals/key_metrics_quarter/{SYMBOL}.parquet
    data/fundamentals/ratios_quarter/{SYMBOL}.parquet

Schema columns common to every endpoint file:
    symbol, period_end, period_type, accepted_date, pit_estimated,
    source_endpoint, fetched_at, + endpoint-specific facts.

Refresh policy: full-history fetch + union with the existing cache and
dedup on (symbol, period_end, period_type, accepted_date). Restatements
are preserved as separate rows because they were genuinely available to
the market only on the new `acceptedDate`. The PR13 `fundamentals.as_of`
helper does the latest-accepted lookup and tiebreaks
`pit_estimated=False` over `pit_estimated=True` when both rows are
eligible at the same `bar_date`.

PIT fallback: when FMP omits `acceptedDate` (occasional on pre-2010
rows) we set `accepted_date = period_end + 45 days` and
`pit_estimated=True`. The 45-day window is a conservative upper bound on
SEC filing lag (10-Q deadline is 40 days for large accelerated filers,
45 for accelerated, 90 for smaller reporting companies). Erring late is
the right direction because the alternative is look-ahead.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from pathlib import Path

import polars as pl

from canslim.data.fmp_client import IncomeStatement, KeyMetric

# Conservative upper bound on SEC filing lag (10-Q is 40-45 days for large
# accelerated / accelerated filers; 90 for smaller reporting companies).
# Erring late is correct because the alternative is look-ahead.
PIT_FALLBACK_DAYS = 45


class FundamentalsEndpoint(StrEnum):
    """One per-endpoint parquet directory under `<cache_dir>/fundamentals/`.

    FMP Starter ($29/mo) does NOT support `?period=quarter` on /key-metrics
    or /ratios — those return 402 Premium Query Parameter. The quarterly
    income statement IS available on Starter; key-metrics and ratios are
    annual-only here until an upgrade to a higher plan.
    """

    INCOME_QUARTER = "income_quarter"
    INCOME_ANNUAL = "income_annual"
    KEY_METRICS_ANNUAL = "key_metrics_annual"
    RATIOS_ANNUAL = "ratios_annual"


# Period-type code ("Q" or "A") per endpoint. Explicit map prevents a
# future endpoint addition from inheriting the wrong default.
_PERIOD_TYPE_BY_ENDPOINT: dict[FundamentalsEndpoint, str] = {
    FundamentalsEndpoint.INCOME_QUARTER: "Q",
    FundamentalsEndpoint.INCOME_ANNUAL: "A",
    FundamentalsEndpoint.KEY_METRICS_ANNUAL: "A",
    FundamentalsEndpoint.RATIOS_ANNUAL: "A",
}


def _period_type_for(endpoint: FundamentalsEndpoint) -> str:
    """Q for quarterly endpoints, A for annual."""
    return _PERIOD_TYPE_BY_ENDPOINT[endpoint]


def _pit_anchor(
    accepted_date: datetime | None,
    period_end: date,
) -> tuple[datetime, bool]:
    """Return `(accepted_date, pit_estimated)`.

    Fallback rule: when `accepted_date` is None we estimate
    `period_end + 45 days`, marked `pit_estimated=True`. The estimated value
    is later than the typical real filing date so backtests bias toward
    learning facts *late*, never early.
    """
    if accepted_date is not None:
        return accepted_date, False
    estimated = datetime.combine(period_end, datetime.min.time(), tzinfo=UTC) + (
        timedelta(days=PIT_FALLBACK_DAYS)
    )
    return estimated, True


# -----------------------------------------------------------------------------
# Schemas
# -----------------------------------------------------------------------------

_COMMON_COLUMNS: dict[str, pl.DataType] = {
    "symbol": pl.String(),
    "period_end": pl.Date(),
    "period_type": pl.String(),
    "accepted_date": pl.Datetime(time_zone="UTC"),
    "pit_estimated": pl.Boolean(),
    "source_endpoint": pl.String(),
    "fetched_at": pl.Datetime(time_zone="UTC"),
}

INCOME_COLUMNS: dict[str, pl.DataType] = {
    **_COMMON_COLUMNS,
    "period_label": pl.String(),  # Q1..Q4 | FY
    "calendar_year": pl.Int32(),
    "fiscal_year": pl.Int32(),
    "eps": pl.Float64(),
    "eps_diluted": pl.Float64(),
    "revenue": pl.Float64(),
    "net_income": pl.Float64(),
}

KEY_METRICS_COLUMNS: dict[str, pl.DataType] = {
    **_COMMON_COLUMNS,
    "period_label": pl.String(),
    "roe": pl.Float64(),
    "debt_to_equity": pl.Float64(),
    "current_ratio": pl.Float64(),
    "gross_profit_margin": pl.Float64(),
    "operating_profit_margin": pl.Float64(),
    "net_profit_margin": pl.Float64(),
    "return_on_assets": pl.Float64(),
}

# Ratios share the same shape as key-metrics in our normalised KeyMetric.
RATIOS_COLUMNS = KEY_METRICS_COLUMNS

# Primary key for deduplication across refreshes.
_DEDUP_KEY = ["symbol", "period_end", "period_type", "accepted_date"]


def columns_for(endpoint: FundamentalsEndpoint) -> dict[str, pl.DataType]:
    """Return the parquet schema for `endpoint`."""
    if endpoint == FundamentalsEndpoint.INCOME_QUARTER:
        return INCOME_COLUMNS
    if endpoint == FundamentalsEndpoint.INCOME_ANNUAL:
        return INCOME_COLUMNS
    return KEY_METRICS_COLUMNS  # both key_metrics and ratios share schema


# -----------------------------------------------------------------------------
# Path helpers
# -----------------------------------------------------------------------------


def endpoint_dir(cache_dir: Path, endpoint: FundamentalsEndpoint) -> Path:
    return cache_dir / "fundamentals" / endpoint.value


def parquet_path(
    cache_dir: Path,
    endpoint: FundamentalsEndpoint,
    symbol: str,
) -> Path:
    return endpoint_dir(cache_dir, endpoint) / f"{symbol.upper()}.parquet"


def empty_frame(endpoint: FundamentalsEndpoint) -> pl.DataFrame:
    return pl.DataFrame(schema=columns_for(endpoint))


# -----------------------------------------------------------------------------
# Row builders
# -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IncomeRow:
    """Materialised income-statement row for parquet write."""

    symbol: str
    period_end: date
    period_type: str
    accepted_date: datetime
    pit_estimated: bool
    source_endpoint: str
    fetched_at: datetime
    period_label: str
    calendar_year: int | None
    fiscal_year: int | None
    eps: float | None
    eps_diluted: float | None
    revenue: float | None
    net_income: float | None


@dataclass(frozen=True, slots=True)
class MetricsRow:
    """Materialised key-metrics / ratios row for parquet write."""

    symbol: str
    period_end: date
    period_type: str
    accepted_date: datetime
    pit_estimated: bool
    source_endpoint: str
    fetched_at: datetime
    period_label: str
    roe: float | None
    debt_to_equity: float | None
    current_ratio: float | None
    gross_profit_margin: float | None
    operating_profit_margin: float | None
    net_profit_margin: float | None
    return_on_assets: float | None


def income_to_rows(
    rows: Sequence[IncomeStatement],
    *,
    endpoint: FundamentalsEndpoint,
    fetched_at: datetime,
) -> list[IncomeRow]:
    """Convert FMP IncomeStatement records to materialised IncomeRow."""
    period_type = _period_type_for(endpoint)
    out: list[IncomeRow] = []
    for r in rows:
        accepted, pit_estimated = _pit_anchor(r.accepted_date, r.period_end)
        out.append(
            IncomeRow(
                symbol=r.symbol.upper(),
                period_end=r.period_end,
                period_type=period_type,
                accepted_date=accepted,
                pit_estimated=pit_estimated,
                source_endpoint=endpoint.value,
                fetched_at=fetched_at,
                period_label=r.period,
                calendar_year=r.calendar_year,
                fiscal_year=r.fiscal_year,
                eps=r.eps,
                eps_diluted=r.eps_diluted,
                revenue=r.revenue,
                net_income=r.net_income,
            )
        )
    return out


def metrics_to_rows(
    rows: Sequence[KeyMetric],
    *,
    endpoint: FundamentalsEndpoint,
    fetched_at: datetime,
) -> list[MetricsRow]:
    """Convert FMP KeyMetric records to materialised MetricsRow."""
    period_type = _period_type_for(endpoint)
    out: list[MetricsRow] = []
    for r in rows:
        accepted, pit_estimated = _pit_anchor(r.accepted_date, r.period_end)
        out.append(
            MetricsRow(
                symbol=r.symbol.upper(),
                period_end=r.period_end,
                period_type=period_type,
                accepted_date=accepted,
                pit_estimated=pit_estimated,
                source_endpoint=endpoint.value,
                fetched_at=fetched_at,
                period_label=r.period,
                roe=r.roe,
                debt_to_equity=r.debt_to_equity,
                current_ratio=r.current_ratio,
                gross_profit_margin=r.gross_profit_margin,
                operating_profit_margin=r.operating_profit_margin,
                net_profit_margin=r.net_profit_margin,
                return_on_assets=r.return_on_assets,
            )
        )
    return out


def income_rows_to_frame(rows: Sequence[IncomeRow]) -> pl.DataFrame:
    """Materialise IncomeRow list into the income parquet schema."""
    schema = INCOME_COLUMNS
    if not rows:
        return pl.DataFrame(schema=schema)
    return pl.DataFrame(
        {
            "symbol": [r.symbol for r in rows],
            "period_end": [r.period_end for r in rows],
            "period_type": [r.period_type for r in rows],
            "accepted_date": [r.accepted_date for r in rows],
            "pit_estimated": [r.pit_estimated for r in rows],
            "source_endpoint": [r.source_endpoint for r in rows],
            "fetched_at": [r.fetched_at for r in rows],
            "period_label": [r.period_label for r in rows],
            "calendar_year": [r.calendar_year for r in rows],
            "fiscal_year": [r.fiscal_year for r in rows],
            "eps": [r.eps for r in rows],
            "eps_diluted": [r.eps_diluted for r in rows],
            "revenue": [r.revenue for r in rows],
            "net_income": [r.net_income for r in rows],
        },
        schema=schema,
    ).sort("period_end", "accepted_date")


def metrics_rows_to_frame(rows: Sequence[MetricsRow]) -> pl.DataFrame:
    """Materialise MetricsRow list into the key-metrics / ratios parquet schema."""
    schema = KEY_METRICS_COLUMNS
    if not rows:
        return pl.DataFrame(schema=schema)
    return pl.DataFrame(
        {
            "symbol": [r.symbol for r in rows],
            "period_end": [r.period_end for r in rows],
            "period_type": [r.period_type for r in rows],
            "accepted_date": [r.accepted_date for r in rows],
            "pit_estimated": [r.pit_estimated for r in rows],
            "source_endpoint": [r.source_endpoint for r in rows],
            "fetched_at": [r.fetched_at for r in rows],
            "period_label": [r.period_label for r in rows],
            "roe": [r.roe for r in rows],
            "debt_to_equity": [r.debt_to_equity for r in rows],
            "current_ratio": [r.current_ratio for r in rows],
            "gross_profit_margin": [r.gross_profit_margin for r in rows],
            "operating_profit_margin": [r.operating_profit_margin for r in rows],
            "net_profit_margin": [r.net_profit_margin for r in rows],
            "return_on_assets": [r.return_on_assets for r in rows],
        },
        schema=schema,
    ).sort("period_end", "accepted_date")


# -----------------------------------------------------------------------------
# Read / write / merge
# -----------------------------------------------------------------------------


# Module-level memoization for `load()`. Fundamentals are immutable during a
# backtest run, so repeated `(cache_dir, endpoint, symbol)` reads can reuse the
# previously parsed frame instead of re-reading parquet ~25M times in IS phase.
_LOAD_CACHE: dict[tuple[str, str, str], pl.DataFrame] = {}


def _cache_key(
    cache_dir: Path,
    endpoint: FundamentalsEndpoint,
    symbol: str,
) -> tuple[str, str, str]:
    return (str(cache_dir.resolve()), endpoint.value, symbol.upper())


def load(
    cache_dir: Path,
    endpoint: FundamentalsEndpoint,
    symbol: str,
) -> pl.DataFrame:
    """Load cached parquet for `(endpoint, symbol)` or an empty schema frame."""
    key = _cache_key(cache_dir, endpoint, symbol)
    cached = _LOAD_CACHE.get(key)
    if cached is not None:
        return cached
    path = parquet_path(cache_dir, endpoint, symbol)
    if not path.is_file():
        frame = empty_frame(endpoint)
    else:
        frame = pl.read_parquet(path)
    _LOAD_CACHE[key] = frame
    return frame


def write(
    cache_dir: Path,
    endpoint: FundamentalsEndpoint,
    symbol: str,
    frame: pl.DataFrame,
) -> Path:
    """Write `frame` to `parquet_path(cache_dir, endpoint, symbol)`."""
    path = parquet_path(cache_dir, endpoint, symbol)
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.sort("period_end", "accepted_date").write_parquet(path)
    _LOAD_CACHE.pop(_cache_key(cache_dir, endpoint, symbol), None)
    return path


def clear_load_cache() -> None:
    """Drop the in-memory load() cache. Tests should call this between cases."""
    _LOAD_CACHE.clear()


def merge(existing: pl.DataFrame, new: pl.DataFrame) -> pl.DataFrame:
    """Union `existing` and `new`, dedup on the primary key.

    Dedup key: (symbol, period_end, period_type, accepted_date). Within the
    same dedup key the row with the latest `fetched_at` wins.

    Restatements are preserved as separate rows (different `accepted_date`)
    because the restated value was genuinely only available to the market
    from the new filing date.
    """
    if existing.is_empty():
        return new.sort("period_end", "accepted_date")
    if new.is_empty():
        return existing.sort("period_end", "accepted_date")
    return (
        pl.concat([existing, new], how="vertical_relaxed")
        .sort("fetched_at")
        .unique(subset=_DEDUP_KEY, keep="last", maintain_order=True)
        .sort("period_end", "accepted_date")
    )


def sync_endpoint_frame(
    cache_dir: Path,
    endpoint: FundamentalsEndpoint,
    symbol: str,
    new_frame: pl.DataFrame,
) -> tuple[Path, int, int]:
    """Merge `new_frame` into the on-disk cache for `(endpoint, symbol)`.

    Returns `(path, n_total_after_merge, n_added)` where `n_added` counts
    rows whose dedup key wasn't already in the cache.
    """
    existing = load(cache_dir, endpoint, symbol)
    before = existing.height
    merged = merge(existing, new_frame)
    write(cache_dir, endpoint, symbol, merged)
    return (
        parquet_path(cache_dir, endpoint, symbol),
        merged.height,
        merged.height - before,
    )


__all__ = [
    "INCOME_COLUMNS",
    "KEY_METRICS_COLUMNS",
    "PIT_FALLBACK_DAYS",
    "RATIOS_COLUMNS",
    "FundamentalsEndpoint",
    "IncomeRow",
    "MetricsRow",
    "clear_load_cache",
    "columns_for",
    "empty_frame",
    "endpoint_dir",
    "income_rows_to_frame",
    "income_to_rows",
    "load",
    "merge",
    "metrics_rows_to_frame",
    "metrics_to_rows",
    "parquet_path",
    "sync_endpoint_frame",
    "write",
]
