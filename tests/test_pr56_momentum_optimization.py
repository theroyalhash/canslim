"""Tests for PR56 — Momentum Stage 1-3 optimization (Issue #56).

Coverage breakdown (matches the brief §Tests sections):

* Stage 1 — strict M_regime filter (cases 1-6)
* Stage 2 — ATR trailing exit (cases 7-13)
* Stage 3 — sector concentration cap (cases 14-16)
* PR55 invariance — opt-out paths still work (cases 17-18)
* YAML loader — defaults + partial overrides (cases 19-20)

Most Stage 1 + Stage 2 cases drive the producers (evaluate_m_strict,
atr_trail_exit_decision) directly so we can pin individual cascade
branches; the Stage 3 cases exercise the real
``filter_eligible_by_sector_cap`` against a synthetic portfolio.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from typing import Any  # noqa: E402

from canslim.data.bars import BARS_COLUMNS, write_bars  # noqa: E402
from canslim.strategy.market_state import MarketSnapshot  # noqa: E402
from canslim.strategy.portfolio import Portfolio, Position  # noqa: E402
from canslim.strategy.variants.momentum import (  # noqa: E402
    MomentumExitParams,
    MomentumParams,
    MomentumSectorParams,
    MomentumStrategy,
)
from canslim.strategy.variants.momentum_exit import (  # noqa: E402
    AtrExitDecision,
    atr_trail_exit_decision,
)
from canslim.strategy.variants.momentum_regime import (  # noqa: E402
    MomentumRegimeParams,
    evaluate_m_strict,
)
from canslim.strategy.variants.momentum_sector import (  # noqa: E402
    SectorCapConfig,
    filter_eligible_by_sector_cap,
    load_industry_map,
)

BAR_DATE = date(2024, 6, 28)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _snapshot(
    *,
    close: float = 420.0,
    sma200: float | None = 400.0,
    above: bool | None = None,
) -> MarketSnapshot:
    return MarketSnapshot(
        bar_date=BAR_DATE,
        spy_close=close,
        spy_sma200=sma200,
        above_sma200=(close >= sma200) if (sma200 is not None and above is None) else bool(above),
        dd_today=False,
        dd_count_25d=0,
        allow_new_entries=True,
    )


def _write_spy_with_ma50(cache_dir: Path, *, ma50_above_ma200: bool) -> None:
    """Write a SPY parquet whose last 50-day mean sits above or below 200-day."""
    # Choose a flat-tail series so the math is trivial: bars 1-50 (or
    # 1-200) all share the same close so the MAs are exactly that value.
    closes = (
        [400.0] * 200 + [420.0] * 50  # MA200 ~404, MA50=420 -> MA50>MA200
        if ma50_above_ma200
        else [420.0] * 200 + [400.0] * 50  # MA200 ~416, MA50=400 -> MA50<MA200
    )
    rows = [
        {
            "bar_date": BAR_DATE - timedelta(days=len(closes) - 1 - i),
            "open": closes[i],
            "high": closes[i] * 1.01,
            "low": closes[i] * 0.99,
            "close": closes[i],
            "volume": 50_000_000 + i,
            "trade_count": 100_000,
            "vwap": closes[i],
        }
        for i in range(len(closes))
    ]
    write_bars(cache_dir, "SPY", pl.DataFrame(rows, schema=BARS_COLUMNS))


def _write_vix(cache_dir: Path, *, close: float) -> None:
    """Write a single-row VIX parquet at BAR_DATE."""
    row = {
        "bar_date": BAR_DATE,
        "open": close,
        "high": close * 1.01,
        "low": close * 0.99,
        "close": close,
        "volume": 0,
        "trade_count": 0,
        "vwap": close,
    }
    write_bars(cache_dir, "VIX", pl.DataFrame([row], schema=BARS_COLUMNS))


# ===========================================================================
# Stage 1 — strict M_regime filter
# ===========================================================================


def test_strict_regime_passes_when_all_conditions_met(tmp_path: Path) -> None:
    """Case 1 — SPY>MA200, MA50>MA200, VIX<25 → m.regime_on_strict."""
    _write_spy_with_ma50(tmp_path, ma50_above_ma200=True)
    _write_vix(tmp_path, close=18.0)
    passed, res = evaluate_m_strict(
        snapshot=_snapshot(close=420.0, sma200=400.0),
        regime_params=MomentumRegimeParams(),
        cache_dir=tmp_path,
        bar_date=BAR_DATE,
    )
    assert passed is True
    assert res.reason == "m.regime_on_strict"


def test_strict_regime_rejects_spy_below_ma200(tmp_path: Path) -> None:
    """Case 2 — SPY < MA200 → m.spy_below_ma200."""
    _write_spy_with_ma50(tmp_path, ma50_above_ma200=True)
    _write_vix(tmp_path, close=18.0)
    passed, res = evaluate_m_strict(
        snapshot=_snapshot(close=380.0, sma200=400.0),
        regime_params=MomentumRegimeParams(),
        cache_dir=tmp_path,
        bar_date=BAR_DATE,
    )
    assert passed is False
    assert res.reason == "m.spy_below_ma200"


def test_strict_regime_rejects_ma50_below_ma200(tmp_path: Path) -> None:
    """Case 3 — SPY>MA200 but MA50<MA200 (post-cross) → m.ma50_below_ma200."""
    _write_spy_with_ma50(tmp_path, ma50_above_ma200=False)
    _write_vix(tmp_path, close=18.0)
    passed, res = evaluate_m_strict(
        snapshot=_snapshot(close=420.0, sma200=400.0),
        regime_params=MomentumRegimeParams(),
        cache_dir=tmp_path,
        bar_date=BAR_DATE,
    )
    assert passed is False
    assert res.reason == "m.ma50_below_ma200"


def test_strict_regime_rejects_high_vix(tmp_path: Path) -> None:
    """Case 4 — VIX > 25 → m.vix_high."""
    _write_spy_with_ma50(tmp_path, ma50_above_ma200=True)
    _write_vix(tmp_path, close=30.0)
    passed, res = evaluate_m_strict(
        snapshot=_snapshot(close=420.0, sma200=400.0),
        regime_params=MomentumRegimeParams(),
        cache_dir=tmp_path,
        bar_date=BAR_DATE,
    )
    assert passed is False
    assert res.reason == "m.vix_high"


def test_strict_regime_vix_unavailable_hard_fails(tmp_path: Path) -> None:
    """Case 5 — VIX parquet missing → m.vix_unavailable (graceful fail-closed)."""
    _write_spy_with_ma50(tmp_path, ma50_above_ma200=True)
    # NOTE: no VIX bars written
    passed, res = evaluate_m_strict(
        snapshot=_snapshot(close=420.0, sma200=400.0),
        regime_params=MomentumRegimeParams(),
        cache_dir=tmp_path,
        bar_date=BAR_DATE,
    )
    assert passed is False
    assert res.reason == "m.vix_unavailable"


def test_strict_regime_disabled_returns_passthrough(tmp_path: Path) -> None:
    """Case 6 — m_regime_strict=False → variant uses PR47 fallback in _evaluate_m."""
    # PR55 fixture: SPY history present, VIX absent, MA50 unknown - all
    # irrelevant when m_regime_strict=False, the strict branch never
    # runs. Easier to exercise this via MomentumStrategy itself than via
    # evaluate_m_strict directly.
    _write_spy_with_ma50(tmp_path, ma50_above_ma200=False)  # would fail strict
    params = MomentumParams(regime=MomentumRegimeParams(m_regime_strict=False))
    strat = MomentumStrategy(params)
    # We just assert the regime params propagated; the cascade itself
    # is covered by test_variant_momentum.py PR47 tests.
    assert strat.params.regime.m_regime_strict is False


# ===========================================================================
# Stage 2 — ATR trailing exit
# ===========================================================================


_EXIT_DEFAULTS: dict[str, Any] = {
    "exit_mode": "atr_trail",
    "atr_trail_multiplier": 2.5,
    "atr_trail_unlock_at_r": 1.0,
    "initial_stop_atr_multiplier": 2.0,
    "hard_stop_pct": 0.15,
}


def test_atr_pre_unlock_holds_position_at_initial_stop() -> None:
    """Case 7 — gain < 1R, close > 2xATR stop → no exit."""
    # entry=100, ATR=2 -> initial stop = 100 - 2*2 = 96
    # close=98 > 96 -> hold
    d = atr_trail_exit_decision(
        avg_entry_price=100.0,
        high_water_pct=0.02,  # 2% gain, R = 0.04 -> still pre-unlock
        last_close=98.0,
        atr_14=2.0,
        **_EXIT_DEFAULTS,
    )
    assert isinstance(d, AtrExitDecision)
    assert d.triggered is False
    assert d.stop_level == pytest.approx(96.0)


def test_atr_pre_unlock_exit_when_close_breaks_initial_stop() -> None:
    """Case 7b — gain < 1R, close <= initial stop → e1c.atr_initial."""
    d = atr_trail_exit_decision(
        avg_entry_price=100.0,
        high_water_pct=0.02,
        last_close=95.0,
        atr_14=2.0,
        **_EXIT_DEFAULTS,
    )
    assert d.triggered is True
    assert d.reason == "e1c.atr_initial"
    assert d.stop_level == pytest.approx(96.0)


def test_atr_post_unlock_holds_when_pullback_within_trail() -> None:
    """Case 8 — post-unlock at +5%, close 1xATR below high-water still above trail → hold."""
    # entry=100, ATR=2, R=0.04, hwp=0.05 (just above 1R) -> unlocked
    # high_water_price = 105; trail = 105 - 2.5*2 = 100, clipped at 100
    # close = 103 > 100 -> hold
    d = atr_trail_exit_decision(
        avg_entry_price=100.0,
        high_water_pct=0.05,
        last_close=103.0,
        atr_14=2.0,
        **_EXIT_DEFAULTS,
    )
    assert d.triggered is False
    assert d.stop_level == pytest.approx(100.0)


def test_atr_post_unlock_exits_when_pullback_breaks_trail() -> None:
    """Case 9 — post-unlock at +10%, close breaks 2.5xATR trail → e1c.atr_trail."""
    # entry=100, ATR=2, hwp=0.10 -> high_water_price=110, trail = 110-5 = 105
    # close = 104 < 105 -> exit
    d = atr_trail_exit_decision(
        avg_entry_price=100.0,
        high_water_pct=0.10,
        last_close=104.0,
        atr_14=2.0,
        **_EXIT_DEFAULTS,
    )
    assert d.triggered is True
    assert d.reason == "e1c.atr_trail"
    assert d.stop_level == pytest.approx(105.0)


def test_atr_hard_floor_pre_empts_atr_stop() -> None:
    """Case 10 — close < 15% floor wins over the ATR cascade → e1c.hard_floor."""
    # entry=100, floor=85. close=80 -> hard_floor exit; ATR initial would
    # only kick in at 96, hard_floor comes first.
    d = atr_trail_exit_decision(
        avg_entry_price=100.0,
        high_water_pct=0.02,
        last_close=80.0,
        atr_14=2.0,
        **_EXIT_DEFAULTS,
    )
    assert d.triggered is True
    assert d.reason == "e1c.hard_floor"
    assert d.stop_level == pytest.approx(85.0)


def test_atr_be_after_1r_fallback_keeps_pr50_semantics() -> None:
    """Case 11 — exit_mode='be_after_1r' → ATR cascade is unreachable."""
    d = atr_trail_exit_decision(
        avg_entry_price=100.0,
        high_water_pct=0.10,
        last_close=104.0,
        atr_14=2.0,
        **{**_EXIT_DEFAULTS, "exit_mode": "be_after_1r"},
    )
    assert d.triggered is False  # ATR path skipped; canon e1b handled by plan_exits


def test_atr_missing_feature_uses_hard_floor_only() -> None:
    """Case 12 — atr_14 None → only the hard floor fires."""
    d = atr_trail_exit_decision(
        avg_entry_price=100.0,
        high_water_pct=0.10,
        last_close=95.0,
        atr_14=None,
        **_EXIT_DEFAULTS,
    )
    assert d.triggered is False  # close 95 > hard_floor 85
    d2 = atr_trail_exit_decision(
        avg_entry_price=100.0,
        high_water_pct=0.10,
        last_close=80.0,
        atr_14=None,
        **_EXIT_DEFAULTS,
    )
    assert d2.triggered is True
    assert d2.reason == "e1c.hard_floor"


def test_atr_trail_never_dips_below_breakeven() -> None:
    """Case 13 — once unlocked at +1R the trail stop is clipped at avg_entry."""
    # entry=100, ATR=2, hwp=0.041 (barely above R=0.04). high_water_price = 104.1
    # raw_trail = 104.1 - 2.5*2 = 99.1 -> clipped at 100 (BE)
    d = atr_trail_exit_decision(
        avg_entry_price=100.0,
        high_water_pct=0.041,
        last_close=99.5,
        atr_14=2.0,
        **_EXIT_DEFAULTS,
    )
    assert d.triggered is True
    assert d.reason == "e1c.atr_trail"
    assert d.stop_level == pytest.approx(100.0)


# ===========================================================================
# Stage 3 — sector concentration cap
# ===========================================================================


def _position(symbol: str) -> Position:
    return Position(
        symbol=symbol,
        entry_date=BAR_DATE,
        pivot=100.0,
        shares=10,
        avg_entry_price=100.0,
        cost_basis_usd=1000.0,
        high_water_pct=0.0,
        last_close=100.0,
        bars_held=1,
    )


def _portfolio_with(symbols: list[str]) -> Portfolio:
    p = Portfolio(starting_cash=100_000.0, cash=0.0)
    for sym in symbols:
        p.positions[sym] = _position(sym)
    return p


def test_sector_cap_drops_third_candidate_same_industry() -> None:
    """Case 14 — 2 open semis + candidate semis → dropped."""
    industry = {
        "NVDA": "Semiconductors",
        "AMD": "Semiconductors",
        "AVGO": "Semiconductors",
        "MSFT": "Software",
    }
    config = SectorCapConfig(max_per_sector_group=2, industry_by_symbol=industry)
    portfolio = _portfolio_with(["NVDA", "AMD"])
    eligible = [("AVGO", 100.0), ("MSFT", 200.0)]
    out, dropped = filter_eligible_by_sector_cap(
        eligible=eligible, portfolio=portfolio, config=config
    )
    assert ("AVGO", 100.0) not in out
    assert ("MSFT", 200.0) in out
    assert dropped == {"Semiconductors": 1}


def test_sector_cap_allows_different_industry() -> None:
    """Case 15 — 2 open semis + candidate software → passes."""
    industry = {
        "NVDA": "Semiconductors",
        "AMD": "Semiconductors",
        "MSFT": "Software",
    }
    config = SectorCapConfig(max_per_sector_group=2, industry_by_symbol=industry)
    portfolio = _portfolio_with(["NVDA", "AMD"])
    eligible = [("MSFT", 100.0)]
    out, dropped = filter_eligible_by_sector_cap(
        eligible=eligible, portfolio=portfolio, config=config
    )
    assert out == [("MSFT", 100.0)]
    assert dropped == {}


def test_sector_cap_unmapped_symbol_passes_through() -> None:
    """Case 16 — symbol absent from industry map → preserves PR55 behaviour."""
    industry = {"NVDA": "Semiconductors"}
    config = SectorCapConfig(max_per_sector_group=2, industry_by_symbol=industry)
    portfolio = _portfolio_with(["NVDA"])
    eligible = [("UNKNOWN", 100.0)]
    out, _ = filter_eligible_by_sector_cap(eligible=eligible, portfolio=portfolio, config=config)
    assert out == [("UNKNOWN", 100.0)]


def test_sector_cap_intra_bar_respects_cap_after_first_fill() -> None:
    """Bonus — two semis candidates on same bar, cap=2 (one already open) → only 1 admitted."""
    industry = {
        "NVDA": "Semiconductors",
        "AMD": "Semiconductors",
        "AVGO": "Semiconductors",
    }
    config = SectorCapConfig(max_per_sector_group=2, industry_by_symbol=industry)
    portfolio = _portfolio_with(["NVDA"])  # 1 open semi
    eligible = [("AMD", 100.0), ("AVGO", 99.0)]
    out, dropped = filter_eligible_by_sector_cap(
        eligible=eligible, portfolio=portfolio, config=config
    )
    # AMD fills the second slot, AVGO blocked.
    assert ("AMD", 100.0) in out
    assert ("AVGO", 99.0) not in out
    assert dropped == {"Semiconductors": 1}


def test_load_industry_map_missing_parquet_returns_empty(tmp_path: Path) -> None:
    """Bonus — universe.parquet absent → graceful empty map."""
    assert load_industry_map(tmp_path) == {}


# ===========================================================================
# PR55 invariance (opt-out paths)
# ===========================================================================


def test_pr55_opt_out_with_all_stages_disabled() -> None:
    """Case 17 — every stage knob disabled → variant returns PR55-equivalent params."""
    params = MomentumParams(
        regime=MomentumRegimeParams(m_regime_strict=False),
        exit_=MomentumExitParams(exit_mode="be_after_1r"),
        sector=MomentumSectorParams(max_per_sector_group=None),
    )
    strat = MomentumStrategy(params)
    assert strat.params.regime.m_regime_strict is False
    assert strat.params.exit_.exit_mode == "be_after_1r"
    assert strat.params.sector.max_per_sector_group is None


def test_canon_default_momentum_params_ship_stage_1_3_on() -> None:
    """Case 18 — default MomentumStrategy() ships PR56 stages 1-3 enabled."""
    strat = MomentumStrategy()
    assert strat.params.regime.m_regime_strict is True
    assert strat.params.exit_.exit_mode == "atr_trail"
    assert strat.params.sector.max_per_sector_group == 2


# ===========================================================================
# YAML loader
# ===========================================================================


def test_momentum_params_from_yaml_missing_file_returns_defaults(tmp_path: Path) -> None:
    """Case 19 — absent YAML → dataclass defaults verbatim."""
    p = MomentumParams.from_yaml(tmp_path / "nope.yaml")
    assert p == MomentumParams()


def test_momentum_params_from_yaml_partial_override(tmp_path: Path) -> None:
    """Case 20 — partial YAML overrides only the keys present."""
    cfg = tmp_path / "momentum.yaml"
    cfg.write_text(
        """
regime:
  m_regime_strict: false
  vix_max: null
exit:
  exit_mode: be_after_1r
sector:
  max_per_sector_group: null
""".strip(),
        encoding="utf-8",
    )
    p = MomentumParams.from_yaml(cfg)
    assert p.regime.m_regime_strict is False
    assert p.regime.vix_max is None
    assert p.exit_.exit_mode == "be_after_1r"
    assert p.sector.max_per_sector_group is None
    # Untouched keys keep defaults.
    assert p.exit_.atr_trail_multiplier == 2.5


def test_momentum_default_yaml_ships_stages_1_3_on() -> None:
    """Sanity — config/variants/momentum.yaml ships every stage ON."""
    p = MomentumParams.from_yaml()
    assert p.regime.m_regime_strict is True
    assert p.exit_.exit_mode == "atr_trail"
    assert p.sector.max_per_sector_group == 2
