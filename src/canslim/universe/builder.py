"""Universe builder — survivorship-free, canon-filtered, PIT-correct.

Pipeline:
  1. List active + inactive assets from Alpaca.
  2. Filter by exchange, asset_class, exclude flags from canon.universe.
  3. For inactive assets, derive last-tradable date from last cached bar.
  4. Enrich with FMP /stable/profile for marketCap, sector, ipoDate,
     isEtf, isAdr (one PIT-stable snapshot per build).
  5. Apply canon filters: min_market_cap, min_price, dollar volume, shares,
     min_months_since_ipo, exclude_etf/reit/spac, etc.
  6. Persist to parquet for fast PIT slicing in backtest.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

from canslim.data.alpaca_client import Asset
from canslim.data.fmp_client import CompanyProfile
from canslim.universe.security_filter import classify_security

UNIVERSE_COLUMNS: dict[str, pl.DataType] = {
    "symbol": pl.String(),
    "name": pl.String(),
    "exchange": pl.String(),
    "asset_class": pl.String(),
    "alpaca_status": pl.String(),
    "tradable": pl.Boolean(),
    "last_bar_date": pl.Date(),
    "market_cap": pl.Float64(),
    "sector": pl.String(),
    "industry": pl.String(),
    "ipo_date": pl.Date(),
    "is_etf": pl.Boolean(),
    "is_adr": pl.Boolean(),
    "security_type": pl.String(),
}


@dataclass(frozen=True, slots=True)
class UniverseRow:
    """One enriched universe entry."""

    symbol: str
    name: str
    exchange: str
    asset_class: str
    alpaca_status: str
    tradable: bool
    last_bar_date: date | None
    market_cap: float | None
    sector: str | None
    industry: str | None
    ipo_date: date | None
    is_etf: bool
    is_adr: bool
    security_type: str | None


def enrich(
    assets: list[Asset],
    profiles: Mapping[str, CompanyProfile],
    last_bar_dates: Mapping[str, date | None],
) -> list[UniverseRow]:
    """Join assets with FMP profile + last bar date."""
    rows: list[UniverseRow] = []
    for a in assets:
        prof = profiles.get(a.symbol)
        rows.append(
            UniverseRow(
                symbol=a.symbol,
                name=a.name,
                exchange=a.exchange,
                asset_class=a.asset_class,
                alpaca_status=a.status,
                tradable=a.tradable,
                last_bar_date=last_bar_dates.get(a.symbol),
                market_cap=prof.market_cap if prof else None,
                sector=prof.sector if prof else None,
                industry=prof.industry if prof else None,
                ipo_date=prof.ipo_date if prof else None,
                is_etf=bool(prof.is_etf) if prof else False,
                is_adr=bool(prof.is_adr) if prof else False,
                security_type=prof.security_type if prof else None,
            )
        )
    return rows


def to_frame(rows: list[UniverseRow]) -> pl.DataFrame:
    """Materialise rows into a polars frame with canonical dtypes."""
    if not rows:
        return pl.DataFrame(schema=UNIVERSE_COLUMNS)
    return pl.DataFrame(
        {
            "symbol": [r.symbol for r in rows],
            "name": [r.name for r in rows],
            "exchange": [r.exchange for r in rows],
            "asset_class": [r.asset_class for r in rows],
            "alpaca_status": [r.alpaca_status for r in rows],
            "tradable": [r.tradable for r in rows],
            "last_bar_date": [r.last_bar_date for r in rows],
            "market_cap": [r.market_cap for r in rows],
            "sector": [r.sector for r in rows],
            "industry": [r.industry for r in rows],
            "ipo_date": [r.ipo_date for r in rows],
            "is_etf": [r.is_etf for r in rows],
            "is_adr": [r.is_adr for r in rows],
            "security_type": [r.security_type for r in rows],
        },
        schema=UNIVERSE_COLUMNS,
    ).sort("symbol")


def _is_reit(sector: str | None, industry: str | None) -> bool:
    """FMP marks REITs primarily via GICS industry text."""
    s = (sector or "").lower()
    i = (industry or "").lower()
    return "reit" in s or "reit" in i or "real estate" in s


def _is_common_stock_row(symbol: str, name: str, security_type: str | None) -> bool:
    return classify_security(symbol=symbol, name=name, security_type=security_type).is_common_stock


def apply_static_filters(
    frame: pl.DataFrame,
    *,
    canon: Mapping[str, Any],
) -> pl.DataFrame:
    """Apply non-time-varying, non-numeric universe filters.

    Numeric filters (mcap floor/ceiling, price, dollar-volume, share-volume)
    moved out per Bug 7 — they are PIT predicates applied in the backtest
    engine, not in the universe build. Truly-delisted tickers have current
    mcap = 0 in FMP, so a static `min_market_cap` filter at build time silently
    drops them and breaks survivorship-free. PIT mcap is computed in Phase 3
    from `close x shares_outstanding` on each bar_date.

    What still applies here:
      - exchange whitelist + asset_class == us_equity
      - exclude ETF / ADR / REIT
      - exclude SPAC + junk securities (units, warrants, rights, preferreds,
        depositary shares, debentures) via `security_filter`
    """
    u = canon["universe"]
    exchanges = [str(x).upper() for x in u["exchanges"]]
    excl_etf = bool(u["exclude_etf"])
    excl_adr = bool(u.get("exclude_adr", False))
    excl_reit = bool(u["exclude_reit"])
    excl_spac = bool(u["exclude_spac"])

    out = frame
    out = out.filter(pl.col("exchange").str.to_uppercase().is_in(exchanges))
    out = out.filter(pl.col("asset_class") == "us_equity")
    if excl_etf:
        out = out.filter(~pl.col("is_etf"))
    if excl_adr:
        out = out.filter(~pl.col("is_adr"))
    if excl_reit:
        out = out.with_columns(
            pl.struct(["sector", "industry"])
            .map_elements(
                lambda s: _is_reit(s["sector"], s["industry"]),
                return_dtype=pl.Boolean,
            )
            .alias("_is_reit")
        )
        out = out.filter(~pl.col("_is_reit")).drop("_is_reit")
    if excl_spac:
        out = out.with_columns(
            pl.struct(["symbol", "name", "security_type"])
            .map_elements(
                lambda s: _is_common_stock_row(s["symbol"], s["name"], s["security_type"]),
                return_dtype=pl.Boolean,
            )
            .alias("_is_common")
        )
        out = out.filter(pl.col("_is_common")).drop("_is_common")
    return out


def pit_eligible(
    universe: pl.DataFrame,
    *,
    as_of: date,
    canon: Mapping[str, Any],
) -> pl.DataFrame:
    """PIT-correct slice for `as_of`.

    - Survivorship-free: alive at as_of (active OR last_bar_date >= as_of).
    - IPO seasoning: at least `min_months_since_ipo` since ipo_date.
    - Static canon filters applied separately by caller (`apply_static_filters`).
    """
    u = canon["universe"]
    min_months = int(u["min_months_since_ipo"])
    # Subtract `min_months` calendar months from `as_of`. Days held at 1 for
    # whole-month comparison; the previous expression had an off-by-month
    # at month boundaries (e.g. 2024-12 minus 12 months yielded 2023-01).
    total_months = as_of.year * 12 + (as_of.month - 1) - min_months
    cutoff = date(total_months // 12, (total_months % 12) + 1, 1)

    out = universe
    # Alive at as_of
    out = out.filter(
        (pl.col("alpaca_status") == "active")
        | (
            (pl.col("alpaca_status") == "inactive")
            & pl.col("last_bar_date").is_not_null()
            & (pl.col("last_bar_date") >= as_of)
        )
    )
    # IPO seasoning
    return out.filter(pl.col("ipo_date").is_null() | (pl.col("ipo_date") <= cutoff))


def save_universe(path: Path, frame: pl.DataFrame) -> Path:
    """Persist universe to parquet."""
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(path)
    return path


def load_universe(path: Path) -> pl.DataFrame:
    """Load universe from parquet. Returns empty frame if no file."""
    if not path.is_file():
        return pl.DataFrame(schema=UNIVERSE_COLUMNS)
    return pl.read_parquet(path)


__all__ = [
    "UNIVERSE_COLUMNS",
    "UniverseRow",
    "apply_static_filters",
    "enrich",
    "load_universe",
    "pit_eligible",
    "save_universe",
    "to_frame",
]
