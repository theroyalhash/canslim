"""Tests for the Pure Momentum strategy variant (Issue #47, PR47).

Mirrors the brief §5 case-list: 24 explicit cases covering registry
wiring, the P prerequisites cascade, the M regime gate via SPY MA200,
the MOM threshold gate (p90 mode and zero-threshold mode), the
precompute script + loader, the audit-line / scan_counters wiring,
and canon-invariance.

Most cases drive ``MomentumStrategy.evaluate_entry`` directly with a
hand-built ``EntryContext`` and synthetic features / bars / SPY
parquets under ``tmp_path``.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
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
from canslim.backtest.momentum_thresholds import (  # noqa: E402
    P90_FILENAME,
    build_p90_thresholds,
    clear_p90_cache,
    load_p90_threshold,
    p90_path,
    write_p90_thresholds,
)
from canslim.backtest.scan_counters import (  # noqa: E402
    MOMENTUM_LETTERS,
    ScanCounters,
    summary_lines,
)
from canslim.config import load_canon  # noqa: E402
from canslim.data.bars import BARS_COLUMNS, write_bars  # noqa: E402
from canslim.data.fundamentals import FundamentalsSnapshot  # noqa: E402
from canslim.strategy.canon_view import CanonView  # noqa: E402
from canslim.strategy.gates import EntryContext  # noqa: E402
from canslim.strategy.patterns import PatternMatch  # noqa: E402
from canslim.strategy.rs_rating import RSTable  # noqa: E402
from canslim.strategy.variants import (  # noqa: E402
    CanonStrategy,
    MomentumStrategy,
    get_variant,
    list_variants,
)
from canslim.strategy.variants.momentum import MomentumParams  # noqa: E402
from canslim.strategy.variants.momentum_regime import (  # noqa: E402
    MomentumRegimeParams,
)


def _pr47_baseline_params() -> MomentumParams:
    """PR47 baseline — strict regime disabled, PR47 reasons preserved.

    PR56 (Issue #56) ships strict regime ON by default. These PR47
    tests pin the *original* M-gate semantics (single MA200 check,
    reasons ``m.regime_on`` / ``m.regime_off``) so they keep using
    the explicit opt-out via ``MomentumRegimeParams(m_regime_strict=False)``.
    Stage-1 strict-regime behaviour has its own dedicated tests in
    ``test_pr56_momentum_optimization.py``.
    """
    return MomentumParams(regime=MomentumRegimeParams(m_regime_strict=False))


def _pr47_baseline_strategy() -> MomentumStrategy:
    return MomentumStrategy(_pr47_baseline_params())


# ---------------------------------------------------------------------------
# Fixtures + helpers
# ---------------------------------------------------------------------------

BAR_DATE = date(2024, 6, 28)


@pytest.fixture(autouse=True)
def _reset_caches() -> Iterator[None]:
    """Drop the p90 reader cache between tests so writes are observed."""
    clear_p90_cache()
    yield
    clear_p90_cache()


@pytest.fixture
def canon() -> CanonView:
    return CanonView.from_dict(load_canon())


def _bar_row(*, bar_date: date, close: float, low: float, high: float) -> dict[str, object]:
    return {
        "bar_date": bar_date,
        "open": close,
        "high": high,
        "low": low,
        "close": close,
        "volume": 1_000_000,
        "trade_count": 5_000,
        "vwap": close,
    }


def _bars(n: int, *, end: date, close: float = 100.0) -> pl.DataFrame:
    rows = [
        _bar_row(
            bar_date=end - timedelta(days=n - 1 - i),
            close=close,
            low=close * 0.9,
            high=close * 1.1,
        )
        for i in range(n)
    ]
    return pl.DataFrame(rows, schema=BARS_COLUMNS)


def _write_features(
    cache_dir: Path,
    symbol: str,
    bar_date: date,
    *,
    ma50: float | None = 95.0,
    ma200: float | None = 80.0,
    ma200_slope_50d: float | None = 0.5,
    atr_14: float | None = 1.0,
    mom_12_1: float | None = 0.30,
    dollar_volume_50d: float | None = 10_000_000.0,
    dollar_volume_200d: float | None = 10_000_000.0,
    rs_rank_252: float | None = 0.85,
) -> None:
    out = cache_dir / FEATURES_DIRNAME / f"{symbol.upper()}.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    row: dict[str, object] = {
        "bar_date": bar_date,
        "ma50": ma50,
        "ma200": ma200,
        "ma200_slope_50d": ma200_slope_50d,
        "atr_14": atr_14,
        "mom_12_1": mom_12_1,
        "dollar_volume_50d": dollar_volume_50d,
        "dollar_volume_200d": dollar_volume_200d,
        "rs_rank_252": rs_rank_252,
    }
    for col in FEATURE_COLUMNS:
        row.setdefault(col, None)
    pl.DataFrame([row]).write_parquet(out)


def _write_spy_bars(
    cache_dir: Path,
    *,
    end: date,
    n: int = 220,
    closes: list[float] | None = None,
) -> None:
    """Write SPY OHLCV with ``n`` rows ending at ``end``.

    When ``closes`` is None, defaults to a flat $400 close (which keeps
    MA200 well below close for the bullish-regime tests).
    """
    if closes is None:
        closes = [400.0] * n
    assert len(closes) == n
    rows = [
        {
            "bar_date": end - timedelta(days=n - 1 - i),
            "open": closes[i],
            "high": closes[i] * 1.01,
            "low": closes[i] * 0.99,
            "close": closes[i],
            "volume": 50_000_000 + i,  # monotonically non-decreasing to dodge DD spikes
            "trade_count": 100_000,
            "vwap": closes[i],
        }
        for i in range(n)
    ]
    frame = pl.DataFrame(rows, schema=BARS_COLUMNS)
    write_bars(cache_dir, "SPY", frame)


def _write_p90_file(cache_dir: Path, rows: list[tuple[date, float]]) -> None:
    """Write a precomputed p90 parquet with `(bar_date, p90)` rows."""
    frame = pl.DataFrame(
        {
            "bar_date": [r[0] for r in rows],
            "p90": [r[1] for r in rows],
        }
    )
    write_p90_thresholds(cache_dir, frame)


def _ctx(
    cache_dir: Path,
    *,
    bar_date: date = BAR_DATE,
    symbol: str = "AAA",
    bar_count: int = 252,
    close: float = 100.0,
) -> EntryContext:
    bars = _bars(bar_count, end=bar_date, close=close)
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
        bars_to_date=bars,
        fundamentals=snap,
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={symbol: 99}),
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


# ===========================================================================
# §5.1 Registry (cases 1-2)
# ===========================================================================


def test_momentum_is_registered() -> None:
    """Case 1 — `momentum` appears in list_variants() and order is sorted."""
    variants = list_variants()
    assert "momentum" in variants
    assert variants == sorted(variants)


def test_get_variant_momentum_returns_instance() -> None:
    """Case 2 — get_variant('momentum') returns a MomentumStrategy."""
    v = get_variant("momentum")
    assert isinstance(v, MomentumStrategy)
    assert v.name == "momentum"


# ===========================================================================
# §5.2 P-prerequisites (cases 3-7)
# ===========================================================================


def test_p_fails_no_features(tmp_path: Path, canon: CanonView) -> None:
    """Case 3 — missing features parquet -> p.no_features."""
    ctx = _ctx(tmp_path)
    passed, results = _pr47_baseline_strategy().evaluate_entry(ctx, canon)
    assert passed is False
    assert results[0].name == "P"
    assert results[0].reason == "p.no_features"


def test_p_fails_no_uptrend(tmp_path: Path, canon: CanonView) -> None:
    """Case 4 — ma200_slope_50d <= 0 -> p.no_uptrend."""
    _write_features(tmp_path, "AAA", BAR_DATE, ma200_slope_50d=0.0)
    ctx = _ctx(tmp_path)
    passed, results = _pr47_baseline_strategy().evaluate_entry(ctx, canon)
    assert passed is False
    assert results[0].reason == "p.no_uptrend"


def test_p_fails_illiquid(tmp_path: Path, canon: CanonView) -> None:
    """Case 5 — dollar_volume_50d below threshold -> p.illiquid."""
    _write_features(tmp_path, "AAA", BAR_DATE, dollar_volume_50d=1_000_000.0)
    ctx = _ctx(tmp_path)
    passed, results = _pr47_baseline_strategy().evaluate_entry(ctx, canon)
    assert passed is False
    assert results[0].reason == "p.illiquid"


def test_p_fails_history_short(tmp_path: Path, canon: CanonView) -> None:
    """Case 6 — bars.height < min_history_bars -> p.history_short."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    ctx = _ctx(tmp_path, bar_count=100)  # < 252
    passed, results = _pr47_baseline_strategy().evaluate_entry(ctx, canon)
    assert passed is False
    assert results[0].reason == "p.history_short"


def test_p_passes_all_conditions(tmp_path: Path, canon: CanonView) -> None:
    """Case 7 — every prerequisite OK -> p.ok and cascade continues to M."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    # No SPY bars yet -> M will fail, but at least the P slot must be ok.
    ctx = _ctx(tmp_path)
    passed, results = _pr47_baseline_strategy().evaluate_entry(ctx, canon)
    assert passed is False  # M fails, but P passed
    assert results[0].name == "P"
    assert results[0].passed is True
    assert results[0].reason == "p.ok"


# ===========================================================================
# §5.3 M-gate (cases 8-10)
# ===========================================================================


def test_m_regime_on_when_spy_above_ma200(tmp_path: Path, canon: CanonView) -> None:
    """Case 8 — SPY > MA200 -> m.regime_on (cascade continues to MOM).

    PR47 baseline; strict regime opted out via ``m_regime_strict=False``.
    """
    _write_features(tmp_path, "AAA", BAR_DATE)
    # 220 bars of $400 close gives MA200 = 400; close == 400 -> above_sma200
    # since `>=` is the canon m-gate semantic. Flip last bar to 410 to
    # be unambiguously above.
    closes = [400.0] * 219 + [410.0]
    _write_spy_bars(tmp_path, end=BAR_DATE, n=220, closes=closes)
    _write_p90_file(tmp_path, [(BAR_DATE, 1.0)])  # MOM will fail next
    ctx = _ctx(tmp_path)
    passed, results = _pr47_baseline_strategy().evaluate_entry(ctx, canon)
    assert passed is False  # MOM below p90=1.0
    m_results = [r for r in results if r.name == "M"]
    assert len(m_results) == 1
    assert m_results[0].passed is True
    assert m_results[0].reason == "m.regime_on"


def test_m_regime_off_when_spy_below_ma200(tmp_path: Path, canon: CanonView) -> None:
    """Case 9 — SPY < MA200 -> m.regime_off."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    # MA200 trends to ~$400; latest close $350 -> regime off.
    closes = [400.0] * 219 + [350.0]
    _write_spy_bars(tmp_path, end=BAR_DATE, n=220, closes=closes)
    ctx = _ctx(tmp_path)
    passed, results = _pr47_baseline_strategy().evaluate_entry(ctx, canon)
    assert passed is False
    m_result = next(r for r in results if r.name == "M")
    assert m_result.reason == "m.regime_off"


def test_m_uses_pit_spy_data(tmp_path: Path, canon: CanonView) -> None:
    """Case 10 — bar_date earlier than any SPY history -> regime_unknown."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    # SPY history ends a year before the bar date.
    earlier_end = BAR_DATE - timedelta(days=400)
    _write_spy_bars(tmp_path, end=earlier_end, n=220)
    ctx = _ctx(tmp_path)
    passed, results = _pr47_baseline_strategy().evaluate_entry(ctx, canon)
    assert passed is False
    m_result = next(r for r in results if r.name == "M")
    assert m_result.reason == "m.regime_unknown"


def test_m_no_spy_bars_returns_no_spy_bars(tmp_path: Path, canon: CanonView) -> None:
    """Bonus — entirely missing SPY parquet -> m.no_spy_bars."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    ctx = _ctx(tmp_path)
    passed, results = _pr47_baseline_strategy().evaluate_entry(ctx, canon)
    assert passed is False
    m_result = next(r for r in results if r.name == "M")
    assert m_result.reason == "m.no_spy_bars"


# ===========================================================================
# §5.4 MOM (cases 11-14)
# ===========================================================================


def _spy_bull_regime(cache_dir: Path) -> None:
    closes = [400.0] * 219 + [420.0]
    _write_spy_bars(cache_dir, end=BAR_DATE, n=220, closes=closes)


def test_mom_passes_when_above_p90(tmp_path: Path, canon: CanonView) -> None:
    """Case 11 — mom_12_1 >= p90 threshold -> mom.pass."""
    _write_features(tmp_path, "AAA", BAR_DATE, mom_12_1=0.50)
    _spy_bull_regime(tmp_path)
    _write_p90_file(tmp_path, [(BAR_DATE, 0.30)])
    passed, results = _pr47_baseline_strategy().evaluate_entry(_ctx(tmp_path), canon)
    assert passed is True
    mom_result = next(r for r in results if r.name == "MOM")
    assert mom_result.reason == "mom.pass"
    assert mom_result.value == pytest.approx(0.50)


def test_mom_fails_when_below_p90(tmp_path: Path, canon: CanonView) -> None:
    """Case 12 — mom_12_1 < p90 threshold -> mom.below_p90."""
    _write_features(tmp_path, "AAA", BAR_DATE, mom_12_1=0.05)
    _spy_bull_regime(tmp_path)
    _write_p90_file(tmp_path, [(BAR_DATE, 0.30)])
    passed, results = _pr47_baseline_strategy().evaluate_entry(_ctx(tmp_path), canon)
    assert passed is False
    mom_result = next(r for r in results if r.name == "MOM")
    assert mom_result.reason == "mom.below_p90"
    assert mom_result.value == pytest.approx(0.05)


def test_mom_no_threshold_when_parquet_missing(tmp_path: Path, canon: CanonView) -> None:
    """Case 13 — precompute parquet absent -> mom.no_threshold."""
    _write_features(tmp_path, "AAA", BAR_DATE, mom_12_1=0.40)
    _spy_bull_regime(tmp_path)
    # Note: NO _write_p90_file
    passed, results = _pr47_baseline_strategy().evaluate_entry(_ctx(tmp_path), canon)
    assert passed is False
    mom_result = next(r for r in results if r.name == "MOM")
    assert mom_result.reason == "mom.no_threshold"


def test_mom_uses_zero_threshold_when_p90_disabled(tmp_path: Path, canon: CanonView) -> None:
    """Case 14 — MomentumParams(use_p90_threshold=False) -> pass on positive mom."""
    _write_features(tmp_path, "AAA", BAR_DATE, mom_12_1=0.10)
    _spy_bull_regime(tmp_path)
    # NO p90 parquet, but params disable the threshold.
    strat = MomentumStrategy(
        MomentumParams(
            use_p90_threshold=False,
            regime=MomentumRegimeParams(m_regime_strict=False),
        )
    )
    passed, results = strat.evaluate_entry(_ctx(tmp_path), canon)
    assert passed is True
    mom_result = next(r for r in results if r.name == "MOM")
    assert mom_result.reason == "mom.pass"


def test_mom_zero_threshold_rejects_non_positive(tmp_path: Path, canon: CanonView) -> None:
    """Bonus — zero-threshold mode still rejects mom <= 0."""
    _write_features(tmp_path, "AAA", BAR_DATE, mom_12_1=-0.05)
    _spy_bull_regime(tmp_path)
    strat = MomentumStrategy(
        MomentumParams(
            use_p90_threshold=False,
            regime=MomentumRegimeParams(m_regime_strict=False),
        )
    )
    passed, results = strat.evaluate_entry(_ctx(tmp_path), canon)
    assert passed is False
    mom_result = next(r for r in results if r.name == "MOM")
    assert mom_result.reason == "mom.non_positive"


# ===========================================================================
# §5.5 Cascade (cases 15-17)
# ===========================================================================


def test_momentum_short_circuits_on_p_fail(tmp_path: Path, canon: CanonView) -> None:
    """Case 15 — P fail stops before M/MOM appear in the results list."""
    # No features -> P fails immediately.
    ctx = _ctx(tmp_path)
    _, results = _pr47_baseline_strategy().evaluate_entry(ctx, canon)
    assert [r.name for r in results] == ["P"]


def test_momentum_short_circuits_on_m_fail(tmp_path: Path, canon: CanonView) -> None:
    """Case 16 — M fail leaves no MOM result."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    # No SPY parquet -> M fails with m.no_spy_bars.
    _, results = _pr47_baseline_strategy().evaluate_entry(_ctx(tmp_path), canon)
    assert [r.name for r in results] == ["P", "M"]


def test_momentum_full_pass_returns_3_results(tmp_path: Path, canon: CanonView) -> None:
    """Case 17 — full P/M/MOM pass returns exactly three GateResults."""
    _write_features(tmp_path, "AAA", BAR_DATE, mom_12_1=0.50)
    _spy_bull_regime(tmp_path)
    _write_p90_file(tmp_path, [(BAR_DATE, 0.20)])
    passed, results = _pr47_baseline_strategy().evaluate_entry(_ctx(tmp_path), canon)
    assert passed is True
    assert [r.name for r in results] == ["P", "M", "MOM"]
    assert all(r.passed for r in results)


# ===========================================================================
# §5.6 Threshold script (cases 18-21)
# ===========================================================================


def test_precompute_writes_p90_parquet(tmp_path: Path) -> None:
    """Case 18 — build_p90_thresholds + write produces a readable parquet."""
    feat_dir = tmp_path / FEATURES_DIRNAME
    feat_dir.mkdir(parents=True)
    # Two symbols, three bars each. p90 across the universe should
    # equal the 90th percentile of {0.1, 0.5, 0.2, 0.3, 0.6, 0.4}
    # grouped by bar_date.
    pl.DataFrame(
        {
            "bar_date": [date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 3)],
            "mom_12_1": [0.10, 0.20, 0.30],
        }
    ).write_parquet(feat_dir / "AAA.parquet")
    pl.DataFrame(
        {
            "bar_date": [date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 3)],
            "mom_12_1": [0.50, 0.60, 0.70],
        }
    ).write_parquet(feat_dir / "BBB.parquet")
    frame = build_p90_thresholds(feat_dir)
    out_path = write_p90_thresholds(tmp_path, frame)
    assert out_path == p90_path(tmp_path)
    assert out_path.is_file()
    written = pl.read_parquet(out_path)
    assert set(written.columns) == {"bar_date", "p90"}
    assert written.height == 3


def test_precompute_skips_underscore_files(tmp_path: Path) -> None:
    """Case 19 — build_p90_thresholds ignores files whose stem starts with `_`."""
    feat_dir = tmp_path / FEATURES_DIRNAME
    feat_dir.mkdir(parents=True)
    pl.DataFrame({"bar_date": [date(2024, 1, 1)], "mom_12_1": [0.30]}).write_parquet(
        feat_dir / "AAA.parquet"
    )
    # A pre-existing p90 file should NOT be folded back into the rebuild.
    pl.DataFrame({"bar_date": [date(2024, 1, 1)], "mom_12_1": [99.0]}).write_parquet(
        feat_dir / P90_FILENAME
    )
    frame = build_p90_thresholds(feat_dir)
    # If the underscore file were included, the p90 would be ~99, not 0.3.
    assert frame.height == 1
    row = frame.row(0, named=True)
    assert row["p90"] == pytest.approx(0.30)


def test_precompute_handles_missing_mom_column_gracefully(tmp_path: Path) -> None:
    """Case 20 — parquets without a mom_12_1 column are skipped, not raised."""
    feat_dir = tmp_path / FEATURES_DIRNAME
    feat_dir.mkdir(parents=True)
    # Real feature parquet.
    pl.DataFrame({"bar_date": [date(2024, 1, 1)], "mom_12_1": [0.30]}).write_parquet(
        feat_dir / "AAA.parquet"
    )
    # Corrupt parquet — no mom_12_1.
    pl.DataFrame({"bar_date": [date(2024, 1, 1)], "rs_rank_252": [0.5]}).write_parquet(
        feat_dir / "BBB.parquet"
    )
    frame = build_p90_thresholds(feat_dir)
    assert frame.height == 1
    # And nulls in mom_12_1 are dropped per the spec.
    pl.DataFrame({"bar_date": [date(2024, 1, 2)], "mom_12_1": [None]}).write_parquet(
        feat_dir / "CCC.parquet"
    )
    frame2 = build_p90_thresholds(feat_dir)
    assert frame2.height == 1  # still only the 2024-01-01 row


def test_load_p90_threshold_pit_safe(tmp_path: Path) -> None:
    """Case 21 — bar_date earlier than the earliest row returns None."""
    _write_p90_file(
        tmp_path,
        [
            (date(2024, 1, 5), 0.10),
            (date(2024, 1, 6), 0.15),
        ],
    )
    assert load_p90_threshold(tmp_path, date(2023, 12, 31)) is None
    assert load_p90_threshold(tmp_path, date(2024, 1, 5)) == pytest.approx(0.10)
    assert load_p90_threshold(tmp_path, date(2024, 1, 7)) == pytest.approx(0.15)


# ===========================================================================
# §5.7 Canon invariance (cases 22-24)
# ===========================================================================


def test_canon_baseline_unchanged_after_momentum_registry_added() -> None:
    """Case 22 — get_variant('canon') still returns CanonStrategy."""
    v = get_variant("canon")
    assert isinstance(v, CanonStrategy)
    assert v.name == "canon"


def test_scan_counters_record_gate_failure_accepts_momentum_letters() -> None:
    """Case 23 — record_gate_failure handles P/M/MOM via the letter map."""
    c = ScanCounters()
    for letter in MOMENTUM_LETTERS:
        c.record_gate_failure(letter)
    assert c.gate_P == 1
    assert c.gate_M_regime == 1
    assert c.gate_MOM == 1
    # Canon letters keep working.
    c.record_gate_failure("C")
    assert c.gate_C == 1
    # Unknown letters are silent no-ops.
    c.record_gate_failure("ZZZZ")  # no-op, no exception


def test_audit_line_emits_momentum_block_only_when_nonzero() -> None:
    """Case 24 — to_audit_line stays canon-byte-identical when momentum=0."""
    canon_only = ScanCounters(not_alive=10, gate_C=1)
    line = canon_only.to_audit_line(date(2024, 6, 1))
    assert "momentum=" not in line
    assert "sepa=" not in line  # SEPA also silent — PR46 invariance still holds

    momentum_active = ScanCounters(gate_P=4, gate_MOM=2)
    line2 = momentum_active.to_audit_line(date(2024, 6, 1))
    assert "momentum=(P=4 M_regime=0 MOM=2)" in line2


def test_summary_lines_always_includes_momentum_totals() -> None:
    """Bonus — total_gate_P/M_regime/MOM tokens always present."""
    head, _ = summary_lines(label="IS", n_bars=10, totals=ScanCounters(gate_P=7))
    assert "total_gate_P=7" in head
    assert "total_gate_M_regime=0" in head
    assert "total_gate_MOM=0" in head


def test_momentum_strategy_default_params() -> None:
    """Sanity — MomentumStrategy() with no args uses MomentumParams defaults."""
    s = MomentumStrategy()
    assert s.params.dollar_volume_min == 5_000_000.0
    assert s.params.min_history_bars == 252
    assert s.params.use_p90_threshold is True
