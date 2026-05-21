"""Tests for the breakout52w strategy variant (Issue #50, PR50).

Covers the brief §6 case-list (16 cases) plus engine-level
canon-invariance guards:

* B-gate (52w high breakout + relaxed screen) — 7 cases
* BE-after-1R exit (variant-gated) — 4 cases
* Cascade short-circuits + canon-delegation — 2 cases
* Config loader (YAML defaults / overrides) — 2 cases
* Counters / audit-line wiring — 3 cases
* Canon-path byte-identity invariance — 2 cases

The variant logic is exercised through direct `_evaluate_b` /
`Breakout52wStrategy.evaluate_entry` calls; the exit cascade is
driven through the real `canslim.strategy.strategy.plan_exits` to
verify it is wired correctly end-to-end.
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

from canslim.backtest.features_cache import (  # noqa: E402
    FEATURE_COLUMNS,
    FEATURES_DIRNAME,
)
from canslim.backtest.scan_counters import (  # noqa: E402
    BREAKOUT_LETTERS,
    ScanCounters,
    summary_lines,
)
from canslim.config import load_canon  # noqa: E402
from canslim.data.bars import BARS_COLUMNS  # noqa: E402
from canslim.data.fundamentals import FundamentalsSnapshot  # noqa: E402
from canslim.strategy.canon_view import CanonView  # noqa: E402
from canslim.strategy.gates import EntryContext  # noqa: E402
from canslim.strategy.patterns import PatternMatch  # noqa: E402
from canslim.strategy.portfolio import Portfolio, Position  # noqa: E402
from canslim.strategy.rs_rating import RSTable  # noqa: E402
from canslim.strategy.strategy import plan_exits  # noqa: E402
from canslim.strategy.variants import (  # noqa: E402
    Breakout52wStrategy,
    CanonStrategy,
    get_variant,
    list_variants,
)
from canslim.strategy.variants.breakout52w import (  # noqa: E402
    DEFAULT_BREAKOUT_PARAMS,
    BreakoutEntryParams,
    BreakoutExitParams,
    BreakoutParams,
    _evaluate_b,
)

BAR_DATE = date(2024, 6, 28)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _bars_breakout(
    end: date,
    *,
    n: int = 252,
    base_close: float = 95.0,
    final_close: float = 100.0,
    final_volume: float = 2_000_000.0,
    base_volume: float = 1_000_000.0,
) -> pl.DataFrame:
    """Build a 252-bar series where the LAST bar prints a fresh 52w high
    with elevated volume relative to the trailing 50-day average.

    All bars before the last share `base_close` so the 52w-high search
    pivots on the final close. ``final_volume`` >= 1.4 * base_volume
    satisfies the canon-default volume multiplier.
    """
    rows = []
    for i in range(n):
        bar = end - timedelta(days=n - 1 - i)
        rows.append(
            {
                "bar_date": bar,
                "open": base_close,
                "high": base_close * 1.01,
                "low": base_close * 0.99,
                "close": base_close,
                "volume": int(base_volume),
                "trade_count": 5_000,
                "vwap": base_close,
            }
        )
    rows[-1] = {
        "bar_date": end,
        "open": final_close,
        "high": final_close * 1.01,
        "low": final_close * 0.99,
        "close": final_close,
        "volume": int(final_volume),
        "trade_count": 5_000,
        "vwap": final_close,
    }
    return pl.DataFrame(rows, schema=BARS_COLUMNS)


def _write_features(
    cache_dir: Path,
    symbol: str,
    bar_date: date,
    *,
    ma50: float | None = 95.0,
    ma200: float | None = 80.0,
    ma200_slope_50d: float | None = 0.5,
    rs_rank_252: float | None = 0.85,
    dollar_volume_50d: float | None = 50_000_000.0,
) -> None:
    out = cache_dir / FEATURES_DIRNAME / f"{symbol.upper()}.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    row: dict[str, object] = {
        "bar_date": bar_date,
        "ma50": ma50,
        "ma200": ma200,
        "ma200_slope_50d": ma200_slope_50d,
        "atr_14": 1.0,
        "mom_12_1": 0.25,
        "dollar_volume_50d": dollar_volume_50d,
        "dollar_volume_200d": dollar_volume_50d,
        "rs_rank_252": rs_rank_252,
    }
    for col in FEATURE_COLUMNS:
        row.setdefault(col, None)
    pl.DataFrame([row]).write_parquet(out)


def _ctx(
    *,
    cache_dir: Path,
    symbol: str = "AAA",
    bar_date: date = BAR_DATE,
    bars: pl.DataFrame | None = None,
    rs: int = 95,
) -> EntryContext:
    bars_used = bars if bars is not None else _bars_breakout(bar_date)
    snap = FundamentalsSnapshot(
        symbol=symbol,
        bar_date=bar_date,
        eps_q=None,
        eps_diluted_q=None,
        revenue_q=None,
        net_income_q=None,
        period_end_q=None,
        eps_q_pit_estimated=False,
        eps_a=None,
        revenue_a=None,
        period_end_a=None,
        eps_a_pit_estimated=False,
        roe=None,
        debt_to_equity_km=None,
        return_on_assets_km=None,
        period_end_km=None,
        km_pit_estimated=False,
        debt_to_equity_r=None,
        current_ratio_r=None,
        gross_profit_margin_r=None,
        operating_profit_margin_r=None,
        net_profit_margin_r=None,
        period_end_r=None,
        ratios_pit_estimated=False,
    )
    return EntryContext(
        symbol=symbol,
        bar_date=bar_date,
        bars_to_date=bars_used,
        fundamentals=snap,
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={symbol: rs}),
        ad_snapshot=None,
        pattern=PatternMatch(
            pattern="cup_with_handle",
            bar_date=bar_date,
            pivot=100.0,
            depth=0.20,
            left_lip=100.0,
            bottom=80.0,
            right_wall=100.0,
            length_bars=30,
        ),
        sector_top_ranked=None,
        cache_dir_for_fundamentals=cache_dir,
    )


@pytest.fixture
def canon() -> CanonView:
    return CanonView.from_dict(load_canon())


# ===========================================================================
# §6.1 Registry (cases 1-2)
# ===========================================================================


def test_breakout52w_is_registered() -> None:
    """Case 1 — breakout52w listed and registry order is deterministic."""
    variants = list_variants()
    assert "breakout52w" in variants
    assert variants == sorted(variants)


def test_get_variant_breakout52w_returns_instance() -> None:
    """Case 2 — get_variant('breakout52w') returns a Breakout52wStrategy."""
    v = get_variant("breakout52w")
    assert isinstance(v, Breakout52wStrategy)
    assert v.name == "breakout52w"


# ===========================================================================
# §6.2 B-gate (cases 3-9)
# ===========================================================================


def test_b_no_features_returns_no_features(tmp_path: Path) -> None:
    """Case 3 — missing features parquet -> b.no_features (cascade exits)."""
    ctx = _ctx(cache_dir=tmp_path)
    res = _evaluate_b(ctx, DEFAULT_BREAKOUT_PARAMS.entry)
    assert res.passed is False
    assert res.reason == "b.no_features"


def test_b_insufficient_history_returns_insufficient(tmp_path: Path) -> None:
    """Case 4 — bars.height < lookback -> b.insufficient_history."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    short_bars = _bars_breakout(BAR_DATE, n=100)
    ctx = _ctx(cache_dir=tmp_path, bars=short_bars)
    res = _evaluate_b(ctx, DEFAULT_BREAKOUT_PARAMS.entry)
    assert res.passed is False
    assert res.reason == "b.insufficient_history"


def test_b_below_pivot_fails(tmp_path: Path) -> None:
    """Case 5 — close < 52w_high * (1 - tol) -> b.below_pivot."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    # Final close $90, 52w high stays at $95 -> 95*(1-0.02)=93.1 > 90.
    bars = _bars_breakout(BAR_DATE, base_close=95.0, final_close=90.0)
    ctx = _ctx(cache_dir=tmp_path, bars=bars)
    res = _evaluate_b(ctx, DEFAULT_BREAKOUT_PARAMS.entry)
    assert res.passed is False
    assert res.reason == "b.below_pivot"


def test_b_low_volume_fails(tmp_path: Path) -> None:
    """Case 6 — vol_mult < threshold -> b.low_volume_mult."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    # Final volume == base volume -> mult=1.0 < 1.40.
    bars = _bars_breakout(
        BAR_DATE,
        base_close=95.0,
        final_close=100.0,
        final_volume=1_000_000.0,
        base_volume=1_000_000.0,
    )
    ctx = _ctx(cache_dir=tmp_path, bars=bars)
    res = _evaluate_b(ctx, DEFAULT_BREAKOUT_PARAMS.entry)
    assert res.passed is False
    assert res.reason == "b.low_volume_mult"
    assert res.value is not None and res.value < 1.40


def test_b_below_price_floor_fails(tmp_path: Path) -> None:
    """Case 7 — close < price_min_usd -> b.below_price_floor."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    # Final close $14.50, floor $15.
    bars = _bars_breakout(
        BAR_DATE,
        base_close=10.0,
        final_close=14.50,
        final_volume=2_000_000.0,
        base_volume=1_000_000.0,
    )
    ctx = _ctx(cache_dir=tmp_path, bars=bars)
    res = _evaluate_b(ctx, DEFAULT_BREAKOUT_PARAMS.entry)
    assert res.passed is False
    assert res.reason == "b.below_price_floor"


def test_b_no_uptrend_fails(tmp_path: Path) -> None:
    """Case 8 — MA50 <= MA200 -> b.no_uptrend."""
    _write_features(tmp_path, "AAA", BAR_DATE, ma50=70.0, ma200=80.0)
    ctx = _ctx(cache_dir=tmp_path)
    res = _evaluate_b(ctx, DEFAULT_BREAKOUT_PARAMS.entry)
    assert res.passed is False
    assert res.reason == "b.no_uptrend"


def test_b_rs_rank_below_fails(tmp_path: Path) -> None:
    """Case 9 — rs_rank_252 < threshold -> b.rs_rank_below."""
    _write_features(tmp_path, "AAA", BAR_DATE, rs_rank_252=0.50)
    ctx = _ctx(cache_dir=tmp_path)
    res = _evaluate_b(ctx, DEFAULT_BREAKOUT_PARAMS.entry)
    assert res.passed is False
    assert res.reason == "b.rs_rank_below"


def test_b_pass_at_full_default_threshold(tmp_path: Path) -> None:
    """Case 10 — every rule satisfied -> b.pass."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    ctx = _ctx(cache_dir=tmp_path)
    res = _evaluate_b(ctx, DEFAULT_BREAKOUT_PARAMS.entry)
    assert res.passed is True
    assert res.reason == "b.pass"


# ===========================================================================
# §6.3 Cascade integration (cases 11-12)
# ===========================================================================


def test_cascade_b_failure_short_circuits(tmp_path: Path, canon: CanonView) -> None:
    """Case 11 — B fail halts before L / C / A / S / I are appended."""
    # Force B fail via missing features.
    ctx = _ctx(cache_dir=tmp_path)
    passed, results = Breakout52wStrategy().evaluate_entry(ctx, canon)
    assert passed is False
    assert [r.name for r in results] == ["B"]


def test_cascade_l_relaxed_threshold_blocks_low_rs(tmp_path: Path, canon: CanonView) -> None:
    """Case 12 — L gate uses relaxed canon-scale threshold; RS=60 < 70 fails."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    ctx = _ctx(cache_dir=tmp_path, rs=60)
    passed, results = Breakout52wStrategy().evaluate_entry(ctx, canon)
    assert passed is False
    # B passes; L fails — no C/A/S/I appended.
    assert [r.name for r in results] == ["B", "L"]
    assert results[-1].reason.startswith("l1.rs=60")


# ===========================================================================
# §6.4 Config loader (cases 13-14)
# ===========================================================================


def test_breakout_params_from_yaml_missing_file_returns_defaults(
    tmp_path: Path,
) -> None:
    """Case 13 — absent YAML -> dataclass defaults verbatim."""
    p = BreakoutParams.from_yaml(tmp_path / "nope.yaml")
    assert p == BreakoutParams()
    assert p.entry == BreakoutEntryParams()
    assert p.exit_ == BreakoutExitParams()


def test_breakout_params_from_yaml_partial_override(tmp_path: Path) -> None:
    """Case 14 — partial YAML overrides only the keys present."""
    cfg = tmp_path / "breakout52w.yaml"
    cfg.write_text(
        """
entry:
  rs_rank_252_min: 0.80
  price_min_usd: 25.0
exit:
  enable_breakeven_after_1r: false
""".strip(),
        encoding="utf-8",
    )
    p = BreakoutParams.from_yaml(cfg)
    assert p.entry.rs_rank_252_min == 0.80
    assert p.entry.price_min_usd == 25.0
    assert p.exit_.enable_breakeven_after_1r is False
    # Untouched keys fall back to defaults.
    assert p.entry.breakout_volume_multiplier == 1.40


# ===========================================================================
# §6.5 BE-after-1R exit (cases 15-18)
# ===========================================================================


def _open_portfolio_with_position(
    *,
    symbol: str = "AAA",
    avg_entry_price: float = 100.0,
    shares: int = 100,
    high_water_pct: float = 0.0,
    last_close: float = 100.0,
) -> Portfolio:
    p = Portfolio(starting_cash=100_000.0, cash=0.0)
    p.positions[symbol] = Position(
        symbol=symbol,
        entry_date=date(2024, 5, 1),
        pivot=avg_entry_price,
        shares=shares,
        avg_entry_price=avg_entry_price,
        cost_basis_usd=avg_entry_price * shares,
        high_water_pct=high_water_pct,
        last_close=last_close,
        bars_held=10,
    )
    return p


def _bars_for_close(close: float) -> pl.DataFrame:
    """One-row bars frame that reproduces enough columns for plan_exits."""
    row = {
        "bar_date": BAR_DATE,
        "open": close,
        "high": close * 1.01,
        "low": close * 0.99,
        "close": close,
        "volume": 1_000_000,
        "trade_count": 5_000,
        "vwap": close,
    }
    return pl.DataFrame([row], schema=BARS_COLUMNS)


def test_be_after_1r_fires_on_round_trip(canon: CanonView) -> None:
    """Case 15 — high_water touched +R, close back to entry -> e1b."""
    # avg_entry=$100, high_water touched +8% (above 7% R), now close $99.5
    # -> ret_pct = -0.005 (above hard_stop -7%) but below BE.
    portfolio = _open_portfolio_with_position(
        avg_entry_price=100.0, high_water_pct=0.08, last_close=99.5
    )
    exits = plan_exits(
        portfolio=portfolio,
        bar_date=BAR_DATE,
        bars_by_symbol={"AAA": _bars_for_close(99.5)},
        canon=canon,
        enable_breakeven_after_1r=True,
    )
    assert len(exits) == 1
    assert exits[0].reason == "e1b.breakeven_after_1r"
    assert exits[0].shares_to_sell == 100


def test_be_after_1r_does_not_fire_below_1r(canon: CanonView) -> None:
    """Case 16 — high_water below +R -> e1b suppressed (canon cascade continues)."""
    portfolio = _open_portfolio_with_position(
        avg_entry_price=100.0, high_water_pct=0.05, last_close=99.5
    )
    exits = plan_exits(
        portfolio=portfolio,
        bar_date=BAR_DATE,
        bars_by_symbol={"AAA": _bars_for_close(99.5)},
        canon=canon,
        enable_breakeven_after_1r=True,
    )
    # No exit signal: not below hard_stop, not at BE-eligible high_water.
    assert exits == []


def test_be_after_1r_disabled_when_flag_off(canon: CanonView) -> None:
    """Case 17 — flag OFF -> canon cascade only; high_water+R close==entry no-op."""
    portfolio = _open_portfolio_with_position(
        avg_entry_price=100.0, high_water_pct=0.08, last_close=99.5
    )
    exits = plan_exits(
        portfolio=portfolio,
        bar_date=BAR_DATE,
        bars_by_symbol={"AAA": _bars_for_close(99.5)},
        canon=canon,
        enable_breakeven_after_1r=False,
    )
    assert exits == []


def test_e1_hard_stop_pre_empts_be_when_both_fire(canon: CanonView) -> None:
    """Case 18 — e1 ordered before e1b; -8% close with +R touch -> hard_stop."""
    portfolio = _open_portfolio_with_position(
        avg_entry_price=100.0, high_water_pct=0.08, last_close=92.0
    )
    exits = plan_exits(
        portfolio=portfolio,
        bar_date=BAR_DATE,
        bars_by_symbol={"AAA": _bars_for_close(92.0)},
        canon=canon,
        enable_breakeven_after_1r=True,
    )
    assert len(exits) == 1
    assert exits[0].reason == "e1.hard_stop"


# ===========================================================================
# §6.6 Canon-invariance guards (cases 19-22)
# ===========================================================================


def test_canon_path_exits_byte_identical_when_flag_off(canon: CanonView) -> None:
    """Case 19 — explicit flag-OFF vs no-kwarg produce identical exit lists.

    This pins the BE-after-1R contract: when the variant is not active
    the new branch is unreachable.
    """
    portfolio_no_kwarg = _open_portfolio_with_position(
        avg_entry_price=100.0, high_water_pct=0.08, last_close=99.5
    )
    portfolio_flag_off = _open_portfolio_with_position(
        avg_entry_price=100.0, high_water_pct=0.08, last_close=99.5
    )
    exits_no_kwarg = plan_exits(
        portfolio=portfolio_no_kwarg,
        bar_date=BAR_DATE,
        bars_by_symbol={"AAA": _bars_for_close(99.5)},
        canon=canon,
    )
    exits_flag_off = plan_exits(
        portfolio=portfolio_flag_off,
        bar_date=BAR_DATE,
        bars_by_symbol={"AAA": _bars_for_close(99.5)},
        canon=canon,
        enable_breakeven_after_1r=False,
    )
    assert exits_no_kwarg == exits_flag_off
    assert exits_no_kwarg == []


def test_canon_variant_still_returns_canon_strategy() -> None:
    """Case 20 — get_variant('canon') still returns CanonStrategy."""
    v = get_variant("canon")
    assert isinstance(v, CanonStrategy)
    assert v.name == "canon"


# ===========================================================================
# §6.7 Counters / audit-line wiring (cases 21-24)
# ===========================================================================


def test_scan_counters_record_gate_failure_accepts_b_letter() -> None:
    """Case 21 — record_gate_failure('B') increments gate_B."""
    c = ScanCounters()
    for letter in BREAKOUT_LETTERS:
        c.record_gate_failure(letter)
    assert c.gate_B == 1
    # And canon letters still work.
    c.record_gate_failure("C")
    assert c.gate_C == 1


def test_audit_line_emits_breakout_block_only_when_nonzero() -> None:
    """Case 22 — to_audit_line stays byte-identical when gate_B==0."""
    canon_only = ScanCounters(not_alive=10, gate_C=1)
    line = canon_only.to_audit_line(date(2024, 6, 1))
    assert "breakout52w=" not in line
    assert "sepa=" not in line
    assert "momentum=" not in line

    breakout_active = ScanCounters(gate_B=5)
    line2 = breakout_active.to_audit_line(date(2024, 6, 1))
    assert "breakout52w=(B=5)" in line2


def test_summary_lines_always_includes_breakout_total() -> None:
    """Case 23 — total_gate_B is always appended (substring-matched downstream)."""
    head, _ = summary_lines(label="IS", n_bars=10, totals=ScanCounters(gate_B=3))
    assert "total_gate_B=3" in head


def test_breakout52w_default_params_loads_yaml() -> None:
    """Case 24 — Breakout52wStrategy() reads config/variants/breakout52w.yaml."""
    s = Breakout52wStrategy()
    # Shipped config matches dataclass defaults so the comparison is exact.
    assert s.params.entry.rs_rank_252_min == 0.70
    assert s.params.entry.rs_entry_threshold_relaxed == 70
    assert s.params.entry.price_min_usd == 15.0
    assert s.params.entry.breakout_volume_multiplier == 1.40
    assert s.params.exit_.enable_breakeven_after_1r is True
