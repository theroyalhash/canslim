"""Tests for the per-bar scan funnel counters (PR31).

Two layers:

  1. Unit-level checks of ``ScanCounters`` and ``summary_lines`` in
     isolation \u2014 dataclass arithmetic, audit-line rendering, gate
     bucket safety, percent helper edge cases.
  2. Functional ``scan_candidates`` invocations on hand-built tiny
     bundles that drive each early-continue branch (``not_alive``,
     ``already_held``, ``blacklisted``, ``no_row``, ``fail_universe``,
     ``fail_rs``, ``no_pattern``). We never reach the C/A/N/S/L/I leg
     here \u2014 the fundamentals cache fixture is out of scope for this
     PR and the brief explicitly settles for cheap-filter coverage.
  3. One real engine run on the 12-bar in-memory cache from PR30. It
     stays under the 252-bar warmup so ``scan_candidates`` is not
     invoked; we assert that the window summary lines are still appended
     and that no per-bar funnel lines leak when there was nothing to
     scan.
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

from canslim.backtest.data_prep import SymbolBundle  # noqa: E402
from canslim.backtest.engine import EngineConfig, run_engine  # noqa: E402
from canslim.backtest.engine_scan import scan_candidates  # noqa: E402
from canslim.backtest.scan_counters import (  # noqa: E402
    GATE_LETTERS,
    ScanCounters,
    summary_lines,
)
from canslim.config import load_canon  # noqa: E402
from canslim.data.bars import BARS_COLUMNS, write_bars  # noqa: E402
from canslim.strategy.canon_view import CanonView  # noqa: E402
from canslim.strategy.portfolio import Portfolio  # noqa: E402
from canslim.strategy.rs_rating import RSTable  # noqa: E402

# ---------------------------------------------------------------------------
# Unit tests \u2014 ScanCounters in isolation
# ---------------------------------------------------------------------------


def test_scan_counters_defaults_are_zero() -> None:
    c = ScanCounters()
    assert c.not_alive == 0
    assert c.fail_gates == 0
    assert c.pass_all == 0
    for letter in GATE_LETTERS:
        assert getattr(c, f"gate_{letter}") == 0
    assert c.total_seen() == 0


def test_record_gate_failure_known_letters() -> None:
    c = ScanCounters()
    for letter in GATE_LETTERS:
        c.record_gate_failure(letter)
    for letter in GATE_LETTERS:
        assert getattr(c, f"gate_{letter}") == 1


def test_record_gate_failure_unknown_letter_is_no_op() -> None:
    """An unfamiliar gate letter must NOT raise or bump anything."""
    c = ScanCounters()
    c.record_gate_failure("Z")
    c.record_gate_failure("")
    c.record_gate_failure("CA")  # multi-char also rejected
    for letter in GATE_LETTERS:
        assert getattr(c, f"gate_{letter}") == 0


def test_scan_counters_add_aggregates_every_field() -> None:
    a = ScanCounters(
        not_alive=1,
        already_held=2,
        blacklisted=3,
        no_row=4,
        fail_universe=5,
        fail_rs=6,
        no_pattern=7,
        fail_gates=8,
        pass_all=9,
        gate_C=1,
        gate_A=2,
        gate_N=3,
        gate_S=4,
        gate_L=5,
        gate_I=6,
    )
    b = ScanCounters(
        not_alive=10,
        already_held=20,
        blacklisted=30,
        no_row=40,
        fail_universe=50,
        fail_rs=60,
        no_pattern=70,
        fail_gates=80,
        pass_all=90,
        gate_C=10,
        gate_A=20,
        gate_N=30,
        gate_S=40,
        gate_L=50,
        gate_I=60,
    )
    a.add(b)
    assert a.not_alive == 11
    assert a.fail_gates == 88
    assert a.pass_all == 99
    assert a.gate_C == 11
    assert a.gate_I == 66
    # `total_seen` aggregates the funnel buckets (not the gate sub-buckets).
    assert a.total_seen() == 11 + 22 + 33 + 44 + 55 + 66 + 77 + 88 + 99


def test_audit_line_format_contract() -> None:
    """The audit line must carry every documented token, in order."""
    c = ScanCounters(
        not_alive=2018,
        already_held=0,
        blacklisted=0,
        no_row=0,
        fail_universe=2526,
        fail_rs=918,
        no_pattern=109,
        fail_gates=91,
        pass_all=0,
        gate_C=51,
        gate_A=24,
        gate_N=10,
        gate_S=3,
        gate_L=2,
        gate_I=1,
    )
    line = c.to_audit_line(date(2020, 12, 31))
    # PR32b appended an `armed=(...)` block at the tail; PR31 prefix is
    # preserved verbatim. Default-zero armed fields render as zeros.
    assert line == (
        "scan_funnel bar=2020-12-31 "
        "not_alive=2018 held=0 blacklisted=0 no_row=0 "
        "fail_uni=2526 fail_rs=918 no_pattern=109 fail_gates=91 "
        "(C=51 A=24 N=10 S=3 L=2 I=1) "
        "pass=0 "
        "armed=(new=0 fired=0 expired=0 invalidated=0)"
    )


def test_summary_lines_render_totals_and_percentages() -> None:
    totals = ScanCounters(
        fail_universe=2_200_000,
        fail_rs=810_000,
        no_pattern=95_000,
        fail_gates=80_000,
        gate_C=46_640,  # 58.3%
        gate_A=19_280,  # 24.1%
        gate_N=9_200,  # 11.5%
        gate_S=3_360,  # 4.2%
        gate_L=1_120,  # 1.4%
        gate_I=400,  # 0.5%
    )
    head, breakdown = summary_lines(label="IS", n_bars=878, totals=totals)
    assert head.startswith("scan_funnel_summary window=IS bars=878")
    assert "fail_uni=2200000" in head
    assert "fail_gates=80000" in head
    assert breakdown.startswith("gate_breakdown_pct: ")
    assert "C=58.3%" in breakdown
    assert "A=24.1%" in breakdown
    assert "I=0.5%" in breakdown


def test_summary_lines_zero_fail_gates_is_safe() -> None:
    """If no gate failures, every gate breakdown percent must be 0.0%."""
    totals = ScanCounters(fail_universe=100, pass_all=0)
    head, breakdown = summary_lines(label="OOS", n_bars=12, totals=totals)
    assert "bars=12" in head
    assert "fail_gates=0" in head
    for letter in GATE_LETTERS:
        assert f"{letter}=0.0%" in breakdown


# ---------------------------------------------------------------------------
# Cascade-branch tests \u2014 build a SymbolBundle by hand and drive
# scan_candidates through each early-continue point.
# ---------------------------------------------------------------------------


def _bar_row(
    *,
    bar_date: date,
    close: float,
    dollar_volume_50d: float = 1e9,
    avg_shares_50d: float = 1e7,
) -> dict[str, object]:
    """Produce one row that satisfies the bars schema + universe rollups."""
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
        "dollar_volume_50d": dollar_volume_50d,
        "avg_shares_50d": avg_shares_50d,
        # AD columns left absent intentionally \u2014 universe-numeric never
        # reads them and we never reach `ad_snapshot_for` in these tests.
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


@pytest.fixture
def bar_date() -> date:
    return date(2024, 1, 10)


@pytest.fixture
def portfolio() -> Portfolio:
    return Portfolio(starting_cash=100_000.0, cash=100_000.0)


def test_counter_not_alive(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    bundle = _build_bundle("AAA", [_bar_row(bar_date=bar_date - timedelta(days=5), close=100.0)])
    counters = ScanCounters()
    out = scan_candidates(
        bar_date=bar_date,
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"AAA": bundle},
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={"AAA": 99}),
        counters=counters,
    )
    assert out == []
    assert counters.not_alive == 1
    # Everything else must stay zero \u2014 the cascade must short-circuit.
    assert counters.already_held == 0
    assert counters.fail_universe == 0


def test_counter_already_held(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    bundle = _build_bundle("AAA", [_bar_row(bar_date=bar_date, close=100.0)])
    # Inject a fake position so the cascade hits the `already_held` branch.
    from canslim.strategy.portfolio import Position

    portfolio.positions["AAA"] = Position(
        symbol="AAA",
        entry_date=bar_date - timedelta(days=10),
        pivot=100.0,
        shares=10,
        avg_entry_price=100.0,
        cost_basis_usd=1_000.0,
    )
    counters = ScanCounters()
    scan_candidates(
        bar_date=bar_date,
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"AAA": bundle},
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={"AAA": 99}),
        counters=counters,
    )
    assert counters.already_held == 1
    assert counters.not_alive == 0


def test_counter_blacklisted(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    bundle = _build_bundle("AAA", [_bar_row(bar_date=bar_date, close=100.0)])
    portfolio.blacklist["AAA"] = bar_date + timedelta(days=30)
    counters = ScanCounters()
    scan_candidates(
        bar_date=bar_date,
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"AAA": bundle},
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={"AAA": 99}),
        counters=counters,
    )
    assert counters.blacklisted == 1


def test_counter_fail_universe_low_price(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    # close=1.0 is far below canon.universe.min_price_usd (typically $10+).
    bundle = _build_bundle("CHEAP", [_bar_row(bar_date=bar_date, close=1.0)])
    counters = ScanCounters()
    scan_candidates(
        bar_date=bar_date,
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"CHEAP": bundle},
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={"CHEAP": 99}),
        counters=counters,
    )
    assert counters.fail_universe == 1
    assert counters.fail_rs == 0


def test_counter_fail_rs_low_rating(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    bundle = _build_bundle("OK", [_bar_row(bar_date=bar_date, close=100.0)])
    # canon.l_.rs_entry_threshold is 80+; RS=10 guarantees a fail.
    counters = ScanCounters()
    scan_candidates(
        bar_date=bar_date,
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"OK": bundle},
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={"OK": 10}),
        counters=counters,
    )
    assert counters.fail_rs == 1
    assert counters.fail_universe == 0


def test_counter_fail_rs_missing_rating(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    """Symbol absent from the RS table must also be charged to fail_rs."""
    bundle = _build_bundle("UNRATED", [_bar_row(bar_date=bar_date, close=100.0)])
    counters = ScanCounters()
    scan_candidates(
        bar_date=bar_date,
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"UNRATED": bundle},
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={}),
        counters=counters,
    )
    assert counters.fail_rs == 1


def test_counter_no_pattern_with_passing_filters(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    """A monotonically rising 30-bar history will not form a CWH pattern.

    This drives the cascade past universe + RS into the pattern detector,
    which returns ``None`` because there is no base / handle structure.
    """
    rows = [_bar_row(bar_date=bar_date - timedelta(days=30 - i), close=50.0 + i) for i in range(31)]
    bundle = _build_bundle("GROW", rows)
    counters = ScanCounters()
    scan_candidates(
        bar_date=bar_date,
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"GROW": bundle},
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={"GROW": 99}),
        counters=counters,
    )
    # The cascade must have walked past universe + RS; whichever bucket
    # caught it (no_pattern is the expected one here) must be exactly 1.
    assert counters.fail_universe == 0
    assert counters.fail_rs == 0
    assert counters.pass_all == 0
    assert counters.no_pattern + counters.fail_gates == 1


def test_default_counters_none_path_still_returns_a_list(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    """The function must remain callable without a ``counters`` argument."""
    bundle = _build_bundle("AAA", [_bar_row(bar_date=bar_date - timedelta(days=5), close=100.0)])
    # No counters kw \u2014 cascade allocates one internally and discards it.
    out = scan_candidates(
        bar_date=bar_date,
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"AAA": bundle},
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={"AAA": 99}),
    )
    assert out == []


# ---------------------------------------------------------------------------
# Real engine run \u2014 confirms the summary lines and per-bar audit lines
# land in ``audit_lines`` end-to-end.
# ---------------------------------------------------------------------------


def _build_synthetic_bars(start: date, n_days: int, base_price: float) -> pl.DataFrame:
    rows: list[dict[str, object]] = []
    d = start
    price = base_price
    while len(rows) < n_days:
        if d.weekday() < 5:
            rows.append(
                {
                    "bar_date": d,
                    "open": price,
                    "high": price * 1.01,
                    "low": price * 0.99,
                    "close": price * 1.005,
                    "volume": 1_000_000,
                    "trade_count": 5_000,
                    "vwap": price,
                }
            )
            price *= 1.001
        d += timedelta(days=1)
    return pl.DataFrame(rows, schema=BARS_COLUMNS)


@pytest.fixture
def tiny_cache(tmp_path: Path) -> Path:
    start = date(2024, 1, 2)
    write_bars(tmp_path, "SPY", _build_synthetic_bars(start, n_days=12, base_price=400.0))
    write_bars(tmp_path, "AAPL", _build_synthetic_bars(start, n_days=12, base_price=150.0))
    return tmp_path


def test_engine_appends_window_summary(tiny_cache: Path) -> None:
    """run_engine must terminate the audit log with two summary lines."""
    canon_view = CanonView.from_dict(load_canon())
    cfg = EngineConfig(
        cache_dir=tiny_cache,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 19),
        starting_equity=100_000.0,
        canon=canon_view,
        symbols=["AAPL"],
        window_name="IS",
        progress_every=0,
    )
    _portfolio, _curve, audit = run_engine(cfg)

    # Summary lines must always be present, even when scan_candidates was
    # never invoked (12-bar run sits under the 252-bar warmup gate).
    summary_lines_idx = [
        i for i, line in enumerate(audit) if line.startswith("scan_funnel_summary")
    ]
    breakdown_lines_idx = [
        i for i, line in enumerate(audit) if line.startswith("gate_breakdown_pct: ")
    ]
    assert len(summary_lines_idx) == 1
    assert len(breakdown_lines_idx) == 1
    # `gate_breakdown_pct` line immediately follows the summary head.
    assert breakdown_lines_idx[0] == summary_lines_idx[0] + 1
    # And both precede the engine_end line.
    engine_end_idx = next(i for i, line in enumerate(audit) if line.startswith("engine_end "))
    assert breakdown_lines_idx[0] < engine_end_idx

    # When the scan never ran, no per-bar funnel lines should appear.
    per_bar_lines = [line for line in audit if line.startswith("scan_funnel bar=")]
    assert per_bar_lines == []

    # And the summary itself must report bars=0 / all-zero buckets.
    summary_head = audit[summary_lines_idx[0]]
    assert "bars=0" in summary_head
    assert "fail_gates=0" in summary_head
    assert "pass=0" in summary_head
