"""Universe builder tests."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl

from canslim.data.alpaca_client import Asset
from canslim.data.fmp_client import CompanyProfile
from canslim.universe.builder import (
    UNIVERSE_COLUMNS,
    apply_static_filters,
    enrich,
    load_universe,
    pit_eligible,
    save_universe,
    to_frame,
)


def _asset(
    sym: str,
    *,
    status: str = "active",
    exch: str = "NASDAQ",
    cls: str = "us_equity",
    tradable: bool = True,
    name: str = "Whatever Inc.",
) -> Asset:
    return Asset(
        id=sym,
        symbol=sym,
        name=name,
        exchange=exch,
        asset_class=cls,
        status=status,  # type: ignore[arg-type]
        tradable=tradable,
    )


def _profile(
    sym: str,
    *,
    mcap: float | None = 1_000_000_000,
    sector: str | None = "Technology",
    industry: str | None = "Software",
    ipo: date | None = date(2010, 1, 1),
    etf: bool = False,
    adr: bool = False,
    security_type: str | None = "Common Stock",
) -> CompanyProfile:
    return CompanyProfile(
        symbol=sym,
        market_cap=mcap,
        sector=sector,
        industry=industry,
        ipo_date=ipo,
        is_actively_trading=True,
        is_etf=etf,
        is_adr=adr,
        security_type=security_type,
    )


def _canon() -> dict[str, object]:
    return {
        "universe": {
            "exchanges": ["NASDAQ", "NYSE", "ARCA"],
            "asset_class": "us_equity",
            "include_inactive": True,
            "min_market_cap_usd": 300_000_000,
            "max_market_cap_usd": None,
            "min_price_usd": 10.0,
            "min_avg_daily_dollar_volume_50d_usd": 20_000_000,
            "min_avg_daily_shares_50d": 400_000,
            "exclude_etf": True,
            "exclude_reit": True,
            "exclude_adr": False,
            "exclude_spac": True,
            "min_months_since_ipo": 12,
        }
    }


def test_to_frame_schema_empty() -> None:
    out = to_frame([])
    assert out.is_empty()
    assert dict(out.schema) == UNIVERSE_COLUMNS


def test_enrich_joins_profile_and_last_bar() -> None:
    rows = enrich(
        [_asset("AAPL")],
        {"AAPL": _profile("AAPL", mcap=2_000_000_000)},
        {"AAPL": date(2024, 1, 5)},
    )
    assert len(rows) == 1
    assert rows[0].market_cap == 2_000_000_000
    assert rows[0].last_bar_date == date(2024, 1, 5)


def test_static_filter_no_longer_drops_low_cap() -> None:
    # Bug 7 fix: mcap filter is now PIT in the backtest, not at universe build.
    # Both rows must survive `apply_static_filters` regardless of mcap.
    rows = enrich(
        [_asset("AAA"), _asset("BBB")],
        {"AAA": _profile("AAA", mcap=100_000_000), "BBB": _profile("BBB", mcap=400_000_000)},
        {},
    )
    out = apply_static_filters(to_frame(rows), canon=_canon())
    assert set(out["symbol"].to_list()) == {"AAA", "BBB"}


def test_static_filter_drops_etf() -> None:
    rows = enrich(
        [_asset("SPY"), _asset("AAPL")],
        {"SPY": _profile("SPY", etf=True), "AAPL": _profile("AAPL")},
        {},
    )
    out = apply_static_filters(to_frame(rows), canon=_canon())
    assert out["symbol"].to_list() == ["AAPL"]


def test_static_filter_drops_reit_by_industry() -> None:
    rows = enrich(
        [_asset("PLD")],
        {"PLD": _profile("PLD", sector="Real Estate", industry="REIT - Industrial")},
        {},
    )
    out = apply_static_filters(to_frame(rows), canon=_canon())
    assert out.is_empty()


def test_static_filter_drops_spac_by_name() -> None:
    rows = enrich(
        [_asset("XACQ", name="X Acquisition Corp")],
        {"XACQ": _profile("XACQ")},
        {},
    )
    out = apply_static_filters(to_frame(rows), canon=_canon())
    assert out.is_empty()


def test_static_filter_drops_spac_unit_by_symbol() -> None:
    rows = enrich(
        [_asset("AACQU", name="Artius Acquisition Inc. Unit")],
        {"AACQU": _profile("AACQU", security_type="Unit")},
        {},
    )
    out = apply_static_filters(to_frame(rows), canon=_canon())
    assert out.is_empty()


def test_static_filter_drops_preferred_depositary() -> None:
    rows = enrich(
        [_asset("ACGLP", name="Arch Capital 5.45% Depositary Shares")],
        {"ACGLP": _profile("ACGLP", security_type="Preferred")},
        {},
    )
    out = apply_static_filters(to_frame(rows), canon=_canon())
    assert out.is_empty()


def test_static_filter_wrong_exchange_dropped() -> None:
    rows = enrich(
        [_asset("OTCX", exch="OTC")],
        {"OTCX": _profile("OTCX", mcap=5_000_000_000)},
        {},
    )
    out = apply_static_filters(to_frame(rows), canon=_canon())
    assert out.is_empty()


def test_pit_eligible_survivorship_free() -> None:
    canon = _canon()
    rows = enrich(
        [
            _asset("LIVE", status="active"),
            _asset("DEAD_RECENT", status="inactive"),
            _asset("DEAD_OLD", status="inactive"),
        ],
        {
            "LIVE": _profile("LIVE"),
            "DEAD_RECENT": _profile("DEAD_RECENT"),
            "DEAD_OLD": _profile("DEAD_OLD"),
        },
        {
            "LIVE": date(2026, 4, 1),
            "DEAD_RECENT": date(2023, 6, 30),
            "DEAD_OLD": date(2018, 1, 5),
        },
    )
    universe = to_frame(rows)
    # At 2020-01-01: LIVE and DEAD_RECENT alive (last_bar >= 2020-01-01), DEAD_OLD not.
    eligible = pit_eligible(universe, as_of=date(2020, 1, 1), canon=canon)
    assert set(eligible["symbol"].to_list()) == {"LIVE", "DEAD_RECENT"}
    # At 2024-01-01: only LIVE; DEAD_RECENT delisted by mid-2023.
    eligible2 = pit_eligible(universe, as_of=date(2024, 1, 1), canon=canon)
    assert eligible2["symbol"].to_list() == ["LIVE"]


def test_pit_eligible_ipo_seasoning() -> None:
    canon = _canon()
    fresh = enrich(
        [_asset("NEW", status="active")],
        {"NEW": _profile("NEW", ipo=date(2024, 6, 1))},
        {},
    )
    universe = to_frame(fresh)
    # 6 months after IPO -> still under 12 months min, dropped.
    assert pit_eligible(universe, as_of=date(2024, 12, 1), canon=canon).is_empty()
    # 14 months after -> eligible.
    assert pit_eligible(universe, as_of=date(2025, 8, 1), canon=canon).height == 1


def test_save_and_load_universe_roundtrip(tmp_path: Path) -> None:
    rows = enrich(
        [_asset("AAPL")],
        {"AAPL": _profile("AAPL")},
        {"AAPL": date(2024, 1, 1)},
    )
    path = tmp_path / "u.parquet"
    save_universe(path, to_frame(rows))
    loaded = load_universe(path)
    assert loaded.height == 1
    assert loaded["symbol"].to_list() == ["AAPL"]


def test_load_universe_missing_file_returns_empty(tmp_path: Path) -> None:
    loaded = load_universe(tmp_path / "nope.parquet")
    assert loaded.is_empty()
    assert dict(loaded.schema) == UNIVERSE_COLUMNS


def test_pl_frame_construction_does_not_throw() -> None:
    # Smoke test on the static filter pipeline edge case: empty input.
    out = apply_static_filters(pl.DataFrame(schema=UNIVERSE_COLUMNS), canon=_canon())
    assert out.is_empty()
