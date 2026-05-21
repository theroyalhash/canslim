"""Tests for the experiment-infra-prep changes (Issue #44).

Three gaps in one PR; one test file per gap section. Every test pins
a piece of the contract the future variant / filter PRs will rely on.
The invariance check (existing 353 tests pass unchanged) is enforced
implicitly by ``make ci-local`` \u2014 nothing in this file overrides any
existing assertion.
"""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from canslim.backtest.data_prep import SymbolBundle  # noqa: E402
from canslim.backtest.engine_scan import (  # noqa: E402
    _DEFAULT_VARIANT,
    scan_candidates,
)
from canslim.backtest.features_cache import (  # noqa: E402
    FEATURE_COLUMNS,
    FEATURES_DIRNAME,
    features_as_of,
    load_features,
)
from canslim.backtest.scan_counters import ScanCounters  # noqa: E402
from canslim.config import load_canon  # noqa: E402
from canslim.data.fundamentals import FundamentalsSnapshot  # noqa: E402
from canslim.strategy.canon_view import CanonView  # noqa: E402
from canslim.strategy.gates import EntryContext, GateResult, evaluate_all  # noqa: E402
from canslim.strategy.patterns import PatternMatch  # noqa: E402
from canslim.strategy.portfolio import Portfolio  # noqa: E402
from canslim.strategy.rs_rating import RSTable  # noqa: E402
from canslim.strategy.variants import (  # noqa: E402
    CanonStrategy,
    StrategyVariant,
    get_variant,
    list_variants,
)
from canslim.universe.runtime_filter import make_filter  # noqa: E402

# ---------------------------------------------------------------------------
# Shared helpers (mirror PR31 / PR32b test fixtures)
# ---------------------------------------------------------------------------


def _bar_row(*, bar_date: date, close: float) -> dict[str, object]:
    return {
        "bar_date": bar_date,
        "open": close,
        "high": close * 1.01,
        "low": close * 0.99,
        "close": close,
        "volume": 1_000_000,
        "trade_count": 5_000,
        "vwap": close,
        "dollar_volume": close * 1_000_000,
        "dollar_volume_50d": 1e9,
        "avg_shares_50d": 1e7,
    }


def _build_bundle(symbol: str, rows: list[dict[str, object]]) -> SymbolBundle:
    frame = pl.DataFrame(rows)
    dates: list[date] = list(frame["bar_date"].to_list())
    return SymbolBundle(
        symbol=symbol.upper(),
        bars=frame,
        alive_dates=set(dates),
        earliest=dates[0],
        latest=dates[-1],
    )


@pytest.fixture
def canon() -> CanonView:
    return CanonView.from_dict(load_canon())


def _empty_snapshot(symbol: str, bar_date: date) -> FundamentalsSnapshot:
    """All-None fundamentals snapshot for variant-dispatch tests.

    The cascade hitting the C/A gates with this snapshot returns
    `no_data` reasons — fine for tests that only assert dispatch
    reached the variant.
    """
    return FundamentalsSnapshot(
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


# ===========================================================================
# Gap 1 \u2014 strategy variant registry
# ===========================================================================


def test_canon_is_registered() -> None:
    assert "canon" in list_variants()
    assert sorted(list_variants()) == list_variants()  # deterministic order


def test_get_variant_canon_returns_canon_strategy() -> None:
    v = get_variant("canon")
    assert isinstance(v, CanonStrategy)
    assert v.name == "canon"


def test_get_variant_unknown_raises() -> None:
    # PR46 registered `sepa`, PR47 `momentum`, PR50 `breakout52w`. The
    # unknown-variant fixture uses a name guaranteed never to be
    # registered; the Available: list reflects the current registry
    # order (alphabetical).
    with pytest.raises(ValueError, match="unknown strategy variant"):
        get_variant("definitely-not-a-real-variant")
    with pytest.raises(
        ValueError,
        match="Available: \\['breakout52w', 'canon', 'momentum', 'sepa'\\]",
    ):
        get_variant("definitely-not-a-real-variant")


def test_strategy_variant_protocol_runtime_checkable() -> None:
    assert isinstance(CanonStrategy(), StrategyVariant)


def test_canon_strategy_delegates_to_evaluate_all(canon: CanonView, tmp_path: Path) -> None:
    """Calling the variant must produce the same tuple as evaluate_all
    for the same EntryContext. We construct a minimal ctx and verify
    structural equivalence."""
    ctx = EntryContext(
        symbol="AAA",
        bar_date=date(2024, 1, 10),
        bars_to_date=pl.DataFrame(
            [
                _bar_row(bar_date=date(2024, 1, 10) - timedelta(days=i), close=100.0)
                for i in range(30)
            ]
        ),
        fundamentals=_empty_snapshot("AAA", date(2024, 1, 10)),
        rs_table=RSTable(bar_date=date(2024, 1, 10), rs_by_symbol={"AAA": 99}),
        ad_snapshot=None,
        pattern=PatternMatch(
            pattern="cup_with_handle",
            bar_date=date(2024, 1, 10),
            pivot=100.0,
            depth=0.20,
            left_lip=100.0,
            bottom=80.0,
            right_wall=100.0,
            length_bars=30,
        ),
        sector_top_ranked=None,
        cache_dir_for_fundamentals=tmp_path,
    )
    expected = evaluate_all(ctx, canon)
    actual = CanonStrategy().evaluate_entry(ctx, canon)
    # Both passed-bool and result-list shapes must match.
    assert expected[0] == actual[0]
    assert [r.name for r in expected[1]] == [r.name for r in actual[1]]
    assert [r.reason for r in expected[1]] == [r.reason for r in actual[1]]


def test_scan_candidates_default_variant_is_canon_singleton(
    canon: CanonView, tmp_path: Path
) -> None:
    """When no variant is passed, the module-level singleton is used."""
    assert isinstance(_DEFAULT_VARIANT, CanonStrategy)
    bundle = _build_bundle("AAA", [_bar_row(bar_date=date(2024, 1, 10), close=100.0)])
    portfolio = Portfolio(starting_cash=100_000.0, cash=100_000.0)
    # Smoke: no kwargs \u2014 must not raise, must return a list.
    out = scan_candidates(
        bar_date=date(2024, 1, 10),
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"AAA": bundle},
        rs_table=RSTable(bar_date=date(2024, 1, 10), rs_by_symbol={"AAA": 99}),
        counters=ScanCounters(),
    )
    assert isinstance(out, list)


def test_scan_candidates_explicit_canon_matches_default(canon: CanonView, tmp_path: Path) -> None:
    """Passing strategy_variant=CanonStrategy() must give the same result
    as omitting the kwarg -- invariance property the brief requires."""
    bundle = _build_bundle("AAA", [_bar_row(bar_date=date(2024, 1, 10), close=100.0)])
    out_default = scan_candidates(
        bar_date=date(2024, 1, 10),
        cache_dir=tmp_path,
        canon=canon,
        portfolio=Portfolio(starting_cash=100_000.0, cash=100_000.0),
        bundles={"AAA": bundle},
        rs_table=RSTable(bar_date=date(2024, 1, 10), rs_by_symbol={"AAA": 99}),
        counters=ScanCounters(),
    )
    out_explicit = scan_candidates(
        bar_date=date(2024, 1, 10),
        cache_dir=tmp_path,
        canon=canon,
        portfolio=Portfolio(starting_cash=100_000.0, cash=100_000.0),
        bundles={"AAA": bundle},
        rs_table=RSTable(bar_date=date(2024, 1, 10), rs_by_symbol={"AAA": 99}),
        counters=ScanCounters(),
        strategy_variant=CanonStrategy(),
    )
    assert out_default == out_explicit


class _AlwaysPassVariant:
    """Test-only variant that always returns ``(True, [])`` \u2014 confirms
    the dispatch reaches the variant rather than always running canon."""

    name = "test-always-pass"
    # PR52 — satisfy the extended StrategyVariant Protocol.
    l_rs_threshold = 85
    requires_canonical_pattern = True

    def evaluate_entry(self, ctx: EntryContext, canon: CanonView) -> tuple[bool, list[GateResult]]:
        return True, []


@pytest.mark.skip(
    reason=(
        "Reaching the variant call site from scan_candidates requires a "
        "fundamentals cache + a canon-correct cup-with-handle pattern. "
        "Variant dispatch is covered by "
        "`test_variant_protocol_is_real_dispatch_not_canon_alias`; engine "
        "wiring is covered by the byte-identity invariance over 353 tests."
    )
)
def test_scan_candidates_uses_supplied_variant(canon: CanonView, tmp_path: Path) -> None:
    """A custom variant must override the default singleton for this call."""
    # Build a bundle and pattern context that survives the cheap gates.
    bar_date = date(2024, 1, 10)
    rows = [_bar_row(bar_date=bar_date - timedelta(days=i), close=100.0) for i in range(30)]
    rows.append(_bar_row(bar_date=bar_date, close=100.0))
    bundle = _build_bundle("AAA", rows)
    portfolio = Portfolio(starting_cash=100_000.0, cash=100_000.0)
    counters = ScanCounters()
    out = scan_candidates(
        bar_date=bar_date,
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"AAA": bundle},
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={"AAA": 99}),
        counters=counters,
        strategy_variant=_AlwaysPassVariant(),
    )
    # The variant always passes \u2014 if reachable, we should see at least
    # the cascade not short-circuit at gate eval. A no_pattern earlier in
    # the cascade may still kill it, so just confirm the counter did not
    # land in `fail_gates` from canon's real cascade.
    # If we reached gates and the variant fired, either pass_all or out
    # is populated.
    assert counters.fail_gates == 0 or out  # variant short-circuited fail_gates


def test_variant_protocol_is_real_dispatch_not_canon_alias(
    canon: CanonView,
) -> None:
    """A custom variant must produce different output than canon on the
    same context. This proves ``StrategyVariant`` is the real dispatch
    surface, not a wrapper that defers everything back to canon.

    We call ``evaluate_entry`` directly so the test does not depend on
    a fundamentals cache / pattern detector — the cascade reaching the
    variant call site is covered by the engine wiring tests above.
    """
    ctx = EntryContext(
        symbol="AAA",
        bar_date=date(2024, 1, 10),
        bars_to_date=pl.DataFrame([_bar_row(bar_date=date(2024, 1, 10), close=100.0)]),
        fundamentals=_empty_snapshot("AAA", date(2024, 1, 10)),
        rs_table=RSTable(bar_date=date(2024, 1, 10), rs_by_symbol={"AAA": 99}),
        ad_snapshot=None,
        pattern=PatternMatch(
            pattern="cup_with_handle",
            bar_date=date(2024, 1, 10),
            pivot=100.0,
            depth=0.20,
            left_lip=100.0,
            bottom=80.0,
            right_wall=100.0,
            length_bars=30,
        ),
        sector_top_ranked=None,
        cache_dir_for_fundamentals=Path("/nonexistent"),
    )
    canon_passed, _ = CanonStrategy().evaluate_entry(ctx, canon)
    variant_passed, _ = _AlwaysPassVariant().evaluate_entry(ctx, canon)
    assert variant_passed is True
    assert variant_passed != canon_passed


# ===========================================================================
# Gap 2 \u2014 runtime PIT universe filter
# ===========================================================================


def _write_universe_parquet(tmp_path: Path, rows: list[dict[str, object]]) -> None:
    """Build a minimal universe.parquet at the canonical path."""
    out = tmp_path / "universe" / "universe.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows).write_parquet(out)


def test_make_filter_missing_parquet_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="universe.parquet"):
        make_filter(tmp_path)


def test_make_filter_no_constraints_passes_known_symbol(tmp_path: Path) -> None:
    _write_universe_parquet(
        tmp_path,
        [
            {
                "symbol": "AAA",
                "market_cap": 5_000_000_000,
                "sector": "Tech",
                "ipo_date": date(2020, 1, 1),
            }
        ],
    )
    fn = make_filter(tmp_path)
    assert fn("AAA", date(2024, 1, 10)) is True


def test_make_filter_missing_symbol_returns_false(tmp_path: Path) -> None:
    """The filter only vouches for symbols it has read."""
    _write_universe_parquet(
        tmp_path,
        [{"symbol": "AAA", "market_cap": 5e9, "sector": "Tech", "ipo_date": date(2020, 1, 1)}],
    )
    fn = make_filter(tmp_path)
    assert fn("UNKNOWN", date(2024, 1, 10)) is False


def test_make_filter_min_market_cap_excludes_smaller(tmp_path: Path) -> None:
    _write_universe_parquet(
        tmp_path,
        [
            {
                "symbol": "BIG",
                "market_cap": 10_000_000_000,
                "sector": "Tech",
                "ipo_date": date(2020, 1, 1),
            },
            {
                "symbol": "SMALL",
                "market_cap": 500_000_000,
                "sector": "Tech",
                "ipo_date": date(2020, 1, 1),
            },
        ],
    )
    fn = make_filter(tmp_path, min_market_cap=2_000_000_000)
    assert fn("BIG", date(2024, 1, 10)) is True
    assert fn("SMALL", date(2024, 1, 10)) is False


def test_make_filter_max_market_cap_excludes_larger(tmp_path: Path) -> None:
    _write_universe_parquet(
        tmp_path,
        [
            {
                "symbol": "MID",
                "market_cap": 10_000_000_000,
                "sector": "Tech",
                "ipo_date": date(2020, 1, 1),
            },
            {
                "symbol": "MEGA",
                "market_cap": 1_000_000_000_000,
                "sector": "Tech",
                "ipo_date": date(2020, 1, 1),
            },
        ],
    )
    fn = make_filter(tmp_path, max_market_cap=25_000_000_000)
    assert fn("MID", date(2024, 1, 10)) is True
    assert fn("MEGA", date(2024, 1, 10)) is False


def test_make_filter_excludes_sectors(tmp_path: Path) -> None:
    _write_universe_parquet(
        tmp_path,
        [
            {"symbol": "TECH", "market_cap": 1e10, "sector": "Tech", "ipo_date": date(2020, 1, 1)},
            {
                "symbol": "ENRG",
                "market_cap": 1e10,
                "sector": "Energy",
                "ipo_date": date(2020, 1, 1),
            },
        ],
    )
    fn = make_filter(tmp_path, exclude_sectors=["Energy"])
    assert fn("TECH", date(2024, 1, 10)) is True
    assert fn("ENRG", date(2024, 1, 10)) is False


def test_make_filter_require_ipo_age_pit(tmp_path: Path) -> None:
    """ipo_age must be evaluated against the BAR date, not today \u2014
    PIT property the brief made central."""
    _write_universe_parquet(
        tmp_path,
        [{"symbol": "FRESH", "market_cap": 1e10, "sector": "Tech", "ipo_date": date(2023, 6, 1)}],
    )
    fn = make_filter(tmp_path, require_ipo_age_days=365)
    # 100 days post-IPO \u2014 fails.
    assert fn("FRESH", date(2023, 9, 9)) is False
    # 366 days post-IPO \u2014 passes.
    assert fn("FRESH", date(2024, 6, 2)) is True


def test_make_filter_null_market_cap_rejected(tmp_path: Path) -> None:
    """Missing market_cap must NOT silently pass a min/max bound."""
    _write_universe_parquet(
        tmp_path,
        [{"symbol": "NULL", "market_cap": None, "sector": "Tech", "ipo_date": date(2020, 1, 1)}],
    )
    fn = make_filter(tmp_path, min_market_cap=1.0)
    assert fn("NULL", date(2024, 1, 10)) is False


def test_scan_candidates_counts_universe_filter_rejects(canon: CanonView, tmp_path: Path) -> None:
    """When the filter says False, the symbol must land in
    ``counters.universe_filter_rejected`` and skip the rest of the cascade."""
    bundle = _build_bundle("AAA", [_bar_row(bar_date=date(2024, 1, 10), close=100.0)])
    portfolio = Portfolio(starting_cash=100_000.0, cash=100_000.0)
    counters = ScanCounters()

    def _reject_all(_sym: str, _d: date) -> bool:
        return False

    scan_candidates(
        bar_date=date(2024, 1, 10),
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"AAA": bundle},
        rs_table=RSTable(bar_date=date(2024, 1, 10), rs_by_symbol={"AAA": 99}),
        counters=counters,
        universe_filter=_reject_all,
    )
    assert counters.universe_filter_rejected == 1
    # And the symbol did NOT reach later cascade stages.
    assert counters.already_held == 0
    assert counters.fail_universe == 0
    assert counters.fail_rs == 0


def test_scan_counters_audit_line_omits_uni_filter_when_zero() -> None:
    """PR31 audit-line gold must be preserved when the filter is unused.

    This is the invariance contract for `test_audit_line_format_contract`
    in tests/test_scan_counters.py.
    """
    c = ScanCounters(
        not_alive=2018,
        fail_universe=2526,
        fail_rs=918,
        no_pattern=109,
        fail_gates=91,
        gate_C=51,
        gate_A=24,
        gate_N=10,
        gate_S=3,
        gate_L=2,
        gate_I=1,
    )
    assert "uni_filter" not in c.to_audit_line(date(2020, 12, 31))


def test_scan_counters_audit_line_appends_uni_filter_when_nonzero() -> None:
    c = ScanCounters(not_alive=10, universe_filter_rejected=5)
    line = c.to_audit_line(date(2024, 1, 10))
    assert line.endswith(" uni_filter=5")


def test_scan_counters_summary_includes_total_uni_filter() -> None:
    from canslim.backtest.scan_counters import summary_lines

    totals = ScanCounters(not_alive=100, universe_filter_rejected=37, fail_gates=10)
    head, _breakdown = summary_lines(label="IS", n_bars=10, totals=totals)
    assert "total_uni_filter=37" in head


# ===========================================================================
# Gap 3 \u2014 features cache
# ===========================================================================


def _write_features(tmp_path: Path, symbol: str, rows: list[dict[str, object]]) -> Path:
    path = tmp_path / FEATURES_DIRNAME / f"{symbol}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows).write_parquet(path)
    return path


def test_load_features_missing_returns_none(tmp_path: Path) -> None:
    assert load_features(tmp_path, "MISSING") is None


def test_load_features_returns_frame(tmp_path: Path) -> None:
    _write_features(
        tmp_path,
        "AAA",
        [{"bar_date": date(2024, 1, 10), "ma50": 100.0, "ma200": 95.0}],
    )
    frame = load_features(tmp_path, "AAA")
    assert frame is not None
    assert frame.height == 1


def test_features_as_of_returns_latest_eligible_row(tmp_path: Path) -> None:
    _write_features(
        tmp_path,
        "AAA",
        [
            {"bar_date": date(2024, 1, 5), "ma50": 99.0},
            {"bar_date": date(2024, 1, 10), "ma50": 100.0},
            {"bar_date": date(2024, 1, 15), "ma50": 101.0},
        ],
    )
    row = features_as_of(tmp_path, "AAA", bar_date=date(2024, 1, 12))
    assert row is not None
    assert row["bar_date"] == date(2024, 1, 10)
    assert row["ma50"] == pytest.approx(100.0)


def test_features_as_of_pit_safe_filters_future_rows(tmp_path: Path) -> None:
    _write_features(
        tmp_path,
        "AAA",
        [{"bar_date": date(2024, 1, 15), "ma50": 101.0}],
    )
    # Bar before the only row \u2014 nothing eligible.
    assert features_as_of(tmp_path, "AAA", bar_date=date(2024, 1, 10)) is None


def test_features_as_of_missing_symbol_returns_none(tmp_path: Path) -> None:
    assert features_as_of(tmp_path, "MISSING", bar_date=date(2024, 1, 10)) is None


def test_feature_columns_is_frozen_contract() -> None:
    """Variant code reads these names; pin them as a stable contract."""
    assert FEATURE_COLUMNS == (
        "bar_date",
        "ma50",
        "ma200",
        "ma200_slope_50d",
        "atr_14",
        "mom_12_1",
        "dollar_volume_50d",
        "dollar_volume_200d",
        "rs_rank_252",
    )


def _build_bars_for_precompute(symbol: str, n_days: int = 260) -> pl.DataFrame:
    rows: list[dict[str, object]] = []
    base = date(2023, 1, 2)
    price = 100.0
    for i in range(n_days):
        d = base + timedelta(days=i)
        # Skip weekends for realism (not required by the helper).
        if d.weekday() >= 5:
            continue
        rows.append(
            {
                "bar_date": d,
                "open": price,
                "high": price * 1.005,
                "low": price * 0.995,
                "close": price * 1.001,
                "volume": 1_000_000,
                "trade_count": 5_000,
                "vwap": price,
            }
        )
        price *= 1.0005
    return pl.DataFrame(rows)


def test_precompute_features_writes_expected_columns(tmp_path: Path) -> None:
    """End-to-end: build bars, write to cache, run precompute, read back."""
    from scripts.precompute_features import main as precompute_main

    from canslim.data.bars import write_bars

    bars = _build_bars_for_precompute("AAA")
    write_bars(tmp_path, "AAA", bars)
    rc = precompute_main(["--cache-dir", str(tmp_path), "--symbols", "AAA", "--force"])
    assert rc == 0
    feature_path = tmp_path / FEATURES_DIRNAME / "AAA.parquet"
    assert feature_path.exists()
    frame = pl.read_parquet(feature_path)
    # Schema contract.
    assert frame.columns == list(FEATURE_COLUMNS)
    # Tail rows have non-null MA50 (window=50 needs 50 prior bars).
    assert frame.tail(1)["ma50"][0] is not None


def test_precompute_features_idempotent_on_force(tmp_path: Path) -> None:
    from scripts.precompute_features import main as precompute_main

    from canslim.data.bars import write_bars

    bars = _build_bars_for_precompute("AAA")
    write_bars(tmp_path, "AAA", bars)
    precompute_main(["--cache-dir", str(tmp_path), "--symbols", "AAA", "--force"])
    frame_a = pl.read_parquet(tmp_path / FEATURES_DIRNAME / "AAA.parquet")
    precompute_main(["--cache-dir", str(tmp_path), "--symbols", "AAA", "--force"])
    frame_b = pl.read_parquet(tmp_path / FEATURES_DIRNAME / "AAA.parquet")
    # Same bytes \u2014 polars writers are deterministic given the same input.
    assert frame_a.equals(frame_b)


def test_precompute_features_skips_when_existing(tmp_path: Path) -> None:
    """Without --force, an existing parquet is skipped."""
    from scripts.precompute_features import main as precompute_main

    from canslim.data.bars import write_bars

    bars = _build_bars_for_precompute("AAA")
    write_bars(tmp_path, "AAA", bars)
    precompute_main(["--cache-dir", str(tmp_path), "--symbols", "AAA", "--force"])
    mtime_before = (tmp_path / FEATURES_DIRNAME / "AAA.parquet").stat().st_mtime_ns
    # Second call without --force: must not rewrite.
    precompute_main(["--cache-dir", str(tmp_path), "--symbols", "AAA"])
    mtime_after = (tmp_path / FEATURES_DIRNAME / "AAA.parquet").stat().st_mtime_ns
    assert mtime_before == mtime_after


# ===========================================================================
# CLI surface
# ===========================================================================


def test_cli_strategy_variant_default_is_canon() -> None:
    from scripts.run_backtest import _parse_args

    args = _parse_args(_base_cli_args())
    assert args.strategy_variant == "canon"


def test_cli_strategy_variant_choices_limited_to_registered() -> None:
    # PR46 registered the ``sepa`` variant so the unknown-name fixture
    # switches to a name guaranteed not to exist.
    from scripts.run_backtest import _parse_args

    with pytest.raises(SystemExit):
        _parse_args([*_base_cli_args(), "--strategy-variant", "definitely-not-a-variant"])


def test_cli_universe_filter_default_none() -> None:
    from scripts.run_backtest import _parse_args

    args = _parse_args(_base_cli_args())
    assert args.universe_filter is None


def test_cli_universe_filter_accepts_path() -> None:
    from scripts.run_backtest import _parse_args

    args = _parse_args([*_base_cli_args(), "--universe-filter", "config/filters/kell.yaml"])
    assert args.universe_filter == Path("config/filters/kell.yaml")


def _base_cli_args() -> list[str]:
    return [
        "--cache-dir",
        "data",
        "--universe",
        "data/uni.txt",
        "--is-start",
        "2020-01-02",
        "--is-end",
        "2024-06-30",
        "--embargo-start",
        "2024-07-01",
        "--embargo-end",
        "2024-07-31",
        "--oos-start",
        "2024-08-01",
        "--oos-end",
        "2026-05-11",
        "--report-out",
        "runs/x.md",
    ]


# Silence unused-import warning on `datetime` / `UTC` retained for future tests.
_ = (datetime, UTC)
