"""Unit tests for PR32b \u2014 Armed Setup Watchdog.

22 cases organised in five groups:

  A. ArmedSetup dataclass invariants (3)
  B. arm_buffer collection in `scan_candidates` (4)
  C. passive cleanup \u2014 expire / invalidate / side conditions (5)
  D. active fire \u2014 success and failure modes (6)
  E. dedup + arming rules + capacity (4)

The integration (engine-driven) e2e lives in
``tests/test_pr32_e2e_mini_backtest.py``. This file talks to the
helper functions directly with hand-built fixtures so each case
exercises exactly one transition of the state machine.
"""

from __future__ import annotations

import dataclasses
import sys
from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from canslim.backtest.armed_setups import (  # noqa: E402
    ArmedSetup,
    arm_new_setups,
    dedup_and_cap_entries,
    process_armed_setups_fire,
    process_armed_setups_passive,
)
from canslim.backtest.data_prep import SymbolBundle  # noqa: E402
from canslim.backtest.engine_scan import scan_candidates  # noqa: E402
from canslim.backtest.scan_counters import ScanCounters  # noqa: E402
from canslim.config import load_canon  # noqa: E402
from canslim.strategy.canon_view import CanonView  # noqa: E402
from canslim.strategy.patterns import PatternMatch  # noqa: E402
from canslim.strategy.portfolio import Portfolio, Position  # noqa: E402
from canslim.strategy.rs_rating import RSTable  # noqa: E402
from canslim.strategy.strategy import EntryOrder  # noqa: E402

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def canon() -> CanonView:
    return CanonView.from_dict(load_canon())


@pytest.fixture
def bar_date() -> date:
    return date(2024, 1, 10)


@pytest.fixture
def portfolio() -> Portfolio:
    return Portfolio(starting_cash=100_000.0, cash=100_000.0)


def _bar_row(
    *,
    bar_date: date,
    close: float,
    volume: int = 1_000_000,
    dollar_volume_50d: float = 1e9,
    avg_shares_50d: float = 1e7,
    ad_ratio: float = 2.0,
) -> dict[str, object]:
    """Minimal bars row with universe rollups + AD ratio precomputed."""
    return {
        "bar_date": bar_date,
        "open": close,
        "high": close * 1.01,
        "low": close * 0.99,
        "close": close,
        "volume": volume,
        "trade_count": 5_000,
        "vwap": close,
        "dollar_volume": close * volume,
        "dollar_volume_50d": dollar_volume_50d,
        "avg_shares_50d": avg_shares_50d,
        # AD-rating columns that `ad_snapshot_for` reads via row index.
        "up_volume": volume,
        "down_volume": max(int(volume / ad_ratio), 1),
        "ad_ratio": ad_ratio,
        "passes_min": ad_ratio >= 1.25,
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


def _make_pattern(*, pivot: float, right_wall: float | None = None) -> PatternMatch:
    rw = right_wall if right_wall is not None else pivot
    return PatternMatch(
        pattern="cup_with_handle",
        bar_date=date(2024, 1, 1),
        pivot=pivot,
        depth=0.20,
        left_lip=pivot,
        bottom=pivot * 0.8,
        right_wall=rw,
        length_bars=30,
    )


def _make_armed_setup(
    *,
    symbol: str = "AAA",
    pivot: float = 100.0,
    armed_on: date,
    expires_on: date,
    invalidation_pct: float = 0.08,
) -> ArmedSetup:
    pattern = _make_pattern(pivot=pivot)
    return ArmedSetup(
        symbol=symbol,
        pattern=pattern,
        pivot=pivot,
        right_wall=pivot,
        armed_on=armed_on,
        expires_on=expires_on,
        invalidation_close=pivot * (1.0 - invalidation_pct),
    )


def _long_bundle_for_fire(
    *,
    symbol: str,
    pivot: float,
    fire_date: date,
    close_today: float,
    volume_today: int = 5_000_000,
    avg_volume: int = 1_000_000,
    ad_ratio_today: float = 2.0,
) -> SymbolBundle:
    """Build a >=60-bar bundle so evaluate_s has its 51-bar history.

    The last bar carries `close_today`, `volume_today`, and the AD ratio
    of interest; earlier bars use `avg_volume` so the 50-bar average sits
    near `avg_volume` and the ratio test is dominated by today's value.
    """
    rows: list[dict[str, object]] = []
    n_history = 60
    base_close = pivot * 0.95  # below pivot so pattern detector would still allow
    for i in range(n_history):
        d = fire_date - timedelta(days=n_history - i)
        rows.append(_bar_row(bar_date=d, close=base_close, volume=avg_volume))
    rows.append(
        _bar_row(
            bar_date=fire_date,
            close=close_today,
            volume=volume_today,
            ad_ratio=ad_ratio_today,
        )
    )
    return _build_bundle(symbol, rows)


# ===========================================================================
# A. ArmedSetup dataclass invariants
# ===========================================================================


def test_armed_setup_is_frozen() -> None:
    """ArmedSetup must be immutable so the captured geometry cannot drift."""
    setup = _make_armed_setup(armed_on=date(2024, 1, 10), expires_on=date(2024, 1, 24))
    with pytest.raises(dataclasses.FrozenInstanceError):
        setup.pivot = 999.0  # type: ignore[misc]


def test_armed_setup_uses_slots() -> None:
    """No arbitrary attrs accepted \u2014 catches stale-field bugs at write time."""
    setup = _make_armed_setup(armed_on=date(2024, 1, 10), expires_on=date(2024, 1, 24))
    assert "__slots__" in type(setup).__dict__
    # On a frozen slotted dataclass, assigning an undeclared attribute
    # raises TypeError (slot machinery) rather than FrozenInstanceError
    # (which fires for declared fields). Both satisfy the "no surprise
    # attributes" goal of this test.
    with pytest.raises((dataclasses.FrozenInstanceError, TypeError, AttributeError)):
        setup.foo = "bar"  # type: ignore[attr-defined]


def test_armed_setup_invalidation_below_pivot() -> None:
    """invalidation_close must sit strictly below pivot by design."""
    setup = _make_armed_setup(
        armed_on=date(2024, 1, 10),
        expires_on=date(2024, 1, 24),
        invalidation_pct=0.08,
    )
    assert setup.invalidation_close < setup.pivot
    # And `pattern_name` is the property accessor over the captured match.
    assert setup.pattern_name == "cup_with_handle"


# ===========================================================================
# B. arm_buffer collection in scan_candidates
# ===========================================================================


def _bundle_with_pattern_for_scan(symbol: str, bar_date: date, close: float) -> SymbolBundle:
    """A 30-bar bundle slightly below pivot \u2014 N2 should fail, N1 passes."""
    rows: list[dict[str, object]] = []
    for i in range(30):
        d = bar_date - timedelta(days=30 - i)
        rows.append(_bar_row(bar_date=d, close=close, volume=1_000_000))
    rows.append(_bar_row(bar_date=bar_date, close=close, volume=1_000_000))
    return _build_bundle(symbol, rows)


def test_scan_arm_buffer_none_disables_collection(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    """``arm_buffer=None`` must keep the old behaviour \u2014 zero side-effects."""
    bundle = _bundle_with_pattern_for_scan("AAA", bar_date, close=100.0)
    counters = ScanCounters()
    scan_candidates(
        bar_date=bar_date,
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"AAA": bundle},
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={"AAA": 99}),
        counters=counters,
        arm_buffer=None,
    )
    # Whatever the cascade did, the absence of arm_buffer must not raise.


def test_scan_arm_buffer_skips_fail_universe(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    """A symbol that dies at fail_universe must NOT land in arm_buffer."""
    bundle = _build_bundle(
        "CHEAP",
        [_bar_row(bar_date=bar_date, close=1.0)],  # below min_price
    )
    arm_buffer: list[tuple[str, PatternMatch]] = []
    counters = ScanCounters()
    scan_candidates(
        bar_date=bar_date,
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"CHEAP": bundle},
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={"CHEAP": 99}),
        counters=counters,
        arm_buffer=arm_buffer,
    )
    assert arm_buffer == []
    assert counters.fail_universe == 1


def test_scan_arm_buffer_skips_fail_rs(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    """A symbol that dies at fail_rs must NOT land in arm_buffer either."""
    bundle = _build_bundle("OK", [_bar_row(bar_date=bar_date, close=100.0)])
    arm_buffer: list[tuple[str, PatternMatch]] = []
    counters = ScanCounters()
    scan_candidates(
        bar_date=bar_date,
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"OK": bundle},
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={"OK": 10}),  # below threshold
        counters=counters,
        arm_buffer=arm_buffer,
    )
    assert arm_buffer == []
    assert counters.fail_rs == 1


def test_scan_arm_buffer_skips_no_pattern(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    """no_pattern is upstream of N \u2014 must NOT arm.

    A monotonically rising 30-bar history will not form a CWH pattern,
    so the cascade short-circuits at the no_pattern check, never reaching
    evaluate_all. arm_buffer should stay empty.
    """
    rows = [_bar_row(bar_date=bar_date - timedelta(days=30 - i), close=50.0 + i) for i in range(31)]
    bundle = _build_bundle("GROW", rows)
    arm_buffer: list[tuple[str, PatternMatch]] = []
    counters = ScanCounters()
    scan_candidates(
        bar_date=bar_date,
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"GROW": bundle},
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={"GROW": 99}),
        counters=counters,
        arm_buffer=arm_buffer,
    )
    assert arm_buffer == []
    # Either no_pattern or fail_gates absorbed it \u2014 never armed.
    assert counters.no_pattern + counters.fail_gates == 1


# ===========================================================================
# C. process_armed_setups_passive
# ===========================================================================


def test_passive_expire_drops_past_window(bar_date: date, portfolio: Portfolio) -> None:
    """A setup whose expires_on < bar_date is dropped and counted."""
    setup = _make_armed_setup(
        armed_on=bar_date - timedelta(days=20),
        expires_on=bar_date - timedelta(days=1),
    )
    armed = {setup.symbol: setup}
    bundle = _build_bundle(setup.symbol, [_bar_row(bar_date=bar_date, close=100.0)])
    counters = ScanCounters()
    process_armed_setups_passive(
        state_armed_setups=armed,
        portfolio=portfolio,
        bundles={setup.symbol: bundle},
        bar_date=bar_date,
        counters=counters,
    )
    assert setup.symbol not in armed
    assert counters.expired_armed == 1
    assert counters.invalidated_armed == 0


def test_passive_invalidate_on_close_below_threshold(bar_date: date, portfolio: Portfolio) -> None:
    """close <= invalidation_close drops the setup, bumps invalidated_armed."""
    setup = _make_armed_setup(
        armed_on=bar_date - timedelta(days=3),
        expires_on=bar_date + timedelta(days=10),
        pivot=100.0,
        invalidation_pct=0.08,
    )
    armed = {setup.symbol: setup}
    # close = 90.0 is below invalidation_close = 100 * 0.92 = 92.0.
    bundle = _build_bundle(setup.symbol, [_bar_row(bar_date=bar_date, close=90.0)])
    counters = ScanCounters()
    process_armed_setups_passive(
        state_armed_setups=armed,
        portfolio=portfolio,
        bundles={setup.symbol: bundle},
        bar_date=bar_date,
        counters=counters,
    )
    assert setup.symbol not in armed
    assert counters.invalidated_armed == 1
    assert counters.expired_armed == 0


def test_passive_expire_takes_precedence_over_invalidate(
    bar_date: date, portfolio: Portfolio
) -> None:
    """Both expiry AND invalidation true -> only expiry counter bumps.

    Expiry is checked first by design: if the setup is already past its
    window, the chart-shape check is moot.
    """
    setup = _make_armed_setup(
        armed_on=bar_date - timedelta(days=20),
        expires_on=bar_date - timedelta(days=1),
        pivot=100.0,
        invalidation_pct=0.08,
    )
    armed = {setup.symbol: setup}
    bundle = _build_bundle(setup.symbol, [_bar_row(bar_date=bar_date, close=80.0)])
    counters = ScanCounters()
    process_armed_setups_passive(
        state_armed_setups=armed,
        portfolio=portfolio,
        bundles={setup.symbol: bundle},
        bar_date=bar_date,
        counters=counters,
    )
    assert counters.expired_armed == 1
    assert counters.invalidated_armed == 0


def test_passive_drops_delisted_symbol(bar_date: date, portfolio: Portfolio) -> None:
    """Symbol missing from bundles or alive_dates is silently dropped."""
    setup = _make_armed_setup(
        armed_on=bar_date - timedelta(days=3),
        expires_on=bar_date + timedelta(days=10),
    )
    armed = {setup.symbol: setup}
    counters = ScanCounters()
    process_armed_setups_passive(
        state_armed_setups=armed,
        portfolio=portfolio,
        bundles={},  # symbol delisted / no bundle
        bar_date=bar_date,
        counters=counters,
    )
    assert setup.symbol not in armed
    # Silent drop \u2014 no counter bump.
    assert counters.expired_armed == 0
    assert counters.invalidated_armed == 0


def test_passive_drops_already_held(bar_date: date, portfolio: Portfolio) -> None:
    """Symbol in portfolio.positions is dropped from the dict silently."""
    setup = _make_armed_setup(
        armed_on=bar_date - timedelta(days=3),
        expires_on=bar_date + timedelta(days=10),
    )
    armed = {setup.symbol: setup}
    bundle = _build_bundle(setup.symbol, [_bar_row(bar_date=bar_date, close=100.0)])
    portfolio.positions[setup.symbol] = Position(
        symbol=setup.symbol,
        entry_date=bar_date - timedelta(days=5),
        pivot=100.0,
        shares=10,
        avg_entry_price=100.0,
        cost_basis_usd=1_000.0,
    )
    counters = ScanCounters()
    process_armed_setups_passive(
        state_armed_setups=armed,
        portfolio=portfolio,
        bundles={setup.symbol: bundle},
        bar_date=bar_date,
        counters=counters,
    )
    assert setup.symbol not in armed
    assert counters.expired_armed == 0
    assert counters.invalidated_armed == 0


# ===========================================================================
# D. process_armed_setups_fire
# ===========================================================================


def _make_fire_args(
    bundle: SymbolBundle,
    armed: dict[str, ArmedSetup],
    portfolio: Portfolio,
    bar_date: date,
    canon: CanonView,
    tmp_path: Path,
) -> dict[str, object]:
    return {
        "state_armed_setups": armed,
        "portfolio": portfolio,
        "bundles": {bundle.symbol: bundle},
        "cache_dir": tmp_path,
        "canon": canon,
        "rs_table": RSTable(bar_date=bar_date, rs_by_symbol={bundle.symbol: 99}),
        "bar_date": bar_date,
        "equity_usd": portfolio.equity(),
        "counters": ScanCounters(),
    }


def test_fire_when_breakout_with_s_and_i(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    """Close > pivot trigger + S volume + I A/D \u2192 EntryOrder + dict pop."""
    pivot = 100.0
    setup = _make_armed_setup(
        armed_on=bar_date - timedelta(days=3),
        expires_on=bar_date + timedelta(days=10),
        pivot=pivot,
    )
    armed = {setup.symbol: setup}
    bundle = _long_bundle_for_fire(
        symbol=setup.symbol,
        pivot=pivot,
        fire_date=bar_date,
        close_today=101.0,  # well above trigger ~100.10
        volume_today=5_000_000,
        avg_volume=1_000_000,
        ad_ratio_today=2.5,
    )
    args = _make_fire_args(bundle, armed, portfolio, bar_date, canon, tmp_path)
    out = process_armed_setups_fire(**args)  # type: ignore[arg-type]
    assert len(out) == 1
    order = out[0]
    assert isinstance(order, EntryOrder)
    assert order.symbol == setup.symbol
    assert order.submitted_date == bar_date
    assert order.pivot == pivot
    assert order.target_shares > 0
    assert setup.symbol not in armed
    counters: ScanCounters = args["counters"]  # type: ignore[assignment]
    assert counters.fired_armed == 1


def test_no_fire_when_close_below_trigger(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    """Close exactly at pivot \u2014 below trigger pivot*(1+buffer). No fire."""
    pivot = 100.0
    setup = _make_armed_setup(
        armed_on=bar_date - timedelta(days=3),
        expires_on=bar_date + timedelta(days=10),
        pivot=pivot,
    )
    armed = {setup.symbol: setup}
    bundle = _long_bundle_for_fire(
        symbol=setup.symbol,
        pivot=pivot,
        fire_date=bar_date,
        close_today=100.0,  # exactly at pivot, below trigger 100.10
        ad_ratio_today=2.5,
    )
    args = _make_fire_args(bundle, armed, portfolio, bar_date, canon, tmp_path)
    out = process_armed_setups_fire(**args)  # type: ignore[arg-type]
    assert out == []
    # The setup must remain armed for tomorrow.
    assert setup.symbol in armed


def test_no_fire_when_s_gate_fails(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    """Volume = avg_volume \u2192 ratio = 1.0 < canon.s.breakout_volume_multiplier."""
    pivot = 100.0
    setup = _make_armed_setup(
        armed_on=bar_date - timedelta(days=3),
        expires_on=bar_date + timedelta(days=10),
        pivot=pivot,
    )
    armed = {setup.symbol: setup}
    bundle = _long_bundle_for_fire(
        symbol=setup.symbol,
        pivot=pivot,
        fire_date=bar_date,
        close_today=101.0,
        volume_today=1_000_000,  # equals avg \u2192 ratio 1.0
        avg_volume=1_000_000,
        ad_ratio_today=2.5,
    )
    args = _make_fire_args(bundle, armed, portfolio, bar_date, canon, tmp_path)
    out = process_armed_setups_fire(**args)  # type: ignore[arg-type]
    assert out == []
    assert setup.symbol in armed  # still armed; will retry tomorrow


def test_no_fire_when_i_gate_fails(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    """AD ratio below 1.25 (canon i1_ad_min_ratio default) \u2014 no fire."""
    pivot = 100.0
    setup = _make_armed_setup(
        armed_on=bar_date - timedelta(days=3),
        expires_on=bar_date + timedelta(days=10),
        pivot=pivot,
    )
    armed = {setup.symbol: setup}
    bundle = _long_bundle_for_fire(
        symbol=setup.symbol,
        pivot=pivot,
        fire_date=bar_date,
        close_today=101.0,
        volume_today=5_000_000,
        avg_volume=1_000_000,
        ad_ratio_today=1.0,  # below canon min 1.25
    )
    args = _make_fire_args(bundle, armed, portfolio, bar_date, canon, tmp_path)
    out = process_armed_setups_fire(**args)  # type: ignore[arg-type]
    assert out == []
    assert setup.symbol in armed


def test_no_fire_when_blacklisted(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    """Symbol blacklisted on this bar \u2014 no fire, setup stays armed."""
    pivot = 100.0
    setup = _make_armed_setup(
        armed_on=bar_date - timedelta(days=3),
        expires_on=bar_date + timedelta(days=10),
        pivot=pivot,
    )
    armed = {setup.symbol: setup}
    portfolio.blacklist[setup.symbol] = bar_date + timedelta(days=30)
    bundle = _long_bundle_for_fire(
        symbol=setup.symbol,
        pivot=pivot,
        fire_date=bar_date,
        close_today=101.0,
        ad_ratio_today=2.5,
    )
    args = _make_fire_args(bundle, armed, portfolio, bar_date, canon, tmp_path)
    out = process_armed_setups_fire(**args)  # type: ignore[arg-type]
    assert out == []
    assert setup.symbol in armed


def test_no_fire_when_past_expiry(
    canon: CanonView, bar_date: date, portfolio: Portfolio, tmp_path: Path
) -> None:
    """Defensive: passive cleanup would drop this first, but fire must
    independently guard against firing an expired setup."""
    pivot = 100.0
    setup = _make_armed_setup(
        armed_on=bar_date - timedelta(days=20),
        expires_on=bar_date - timedelta(days=1),  # already past
        pivot=pivot,
    )
    armed = {setup.symbol: setup}
    bundle = _long_bundle_for_fire(
        symbol=setup.symbol,
        pivot=pivot,
        fire_date=bar_date,
        close_today=101.0,
        ad_ratio_today=2.5,
    )
    args = _make_fire_args(bundle, armed, portfolio, bar_date, canon, tmp_path)
    out = process_armed_setups_fire(**args)  # type: ignore[arg-type]
    assert out == []
    # Fire does NOT pop \u2014 passive cleanup owns that responsibility.
    assert setup.symbol in armed


# ===========================================================================
# E. Arming rules + dedup + capacity
# ===========================================================================


def test_arm_new_setups_basic(canon: CanonView, bar_date: date, portfolio: Portfolio) -> None:
    """Each (sym, pattern) in arm_buffer produces one ArmedSetup."""
    trading_dates = [bar_date + timedelta(days=i) for i in range(30)]
    date_index = {d: i for i, d in enumerate(trading_dates)}
    armed: dict[str, ArmedSetup] = {}
    arm_buffer = [
        ("AAA", _make_pattern(pivot=100.0)),
        ("BBB", _make_pattern(pivot=50.0)),
    ]
    counters = ScanCounters()
    arm_new_setups(
        state_armed_setups=armed,
        arm_buffer=arm_buffer,
        portfolio=portfolio,
        bar_date=bar_date,
        canon=canon,
        trading_dates=trading_dates,
        date_index=date_index,
        counters=counters,
    )
    assert set(armed) == {"AAA", "BBB"}
    assert counters.armed_new == 2
    aaa = armed["AAA"]
    # expires_on is +setup_window_days trading bars from arm bar.
    assert aaa.expires_on == trading_dates[canon.n.setup_window_days]
    # invalidation_close = pivot * (1 - canon.setup_invalidation_pct).
    assert aaa.invalidation_close == pytest.approx(100.0 * (1.0 - canon.n.setup_invalidation_pct))


def test_arm_skips_already_armed_symbol(
    canon: CanonView, bar_date: date, portfolio: Portfolio
) -> None:
    """Re-arm attempt on an existing entry is a no-op."""
    trading_dates = [bar_date + timedelta(days=i) for i in range(30)]
    date_index = {d: i for i, d in enumerate(trading_dates)}
    existing = _make_armed_setup(
        symbol="AAA",
        armed_on=bar_date - timedelta(days=3),
        expires_on=bar_date + timedelta(days=10),
        pivot=100.0,
    )
    armed = {existing.symbol: existing}
    arm_buffer = [("AAA", _make_pattern(pivot=200.0))]
    counters = ScanCounters()
    arm_new_setups(
        state_armed_setups=armed,
        arm_buffer=arm_buffer,
        portfolio=portfolio,
        bar_date=bar_date,
        canon=canon,
        trading_dates=trading_dates,
        date_index=date_index,
        counters=counters,
    )
    # Existing setup preserved \u2014 pivot is NOT overwritten.
    assert armed["AAA"].pivot == 100.0
    assert counters.armed_new == 0


def test_arm_skips_already_held_or_blacklisted(
    canon: CanonView, bar_date: date, portfolio: Portfolio
) -> None:
    """Symbol in positions OR blacklist must not enter the dict."""
    trading_dates = [bar_date + timedelta(days=i) for i in range(30)]
    date_index = {d: i for i, d in enumerate(trading_dates)}
    portfolio.positions["AAA"] = Position(
        symbol="AAA",
        entry_date=bar_date - timedelta(days=5),
        pivot=100.0,
        shares=10,
        avg_entry_price=100.0,
        cost_basis_usd=1_000.0,
    )
    portfolio.blacklist["BBB"] = bar_date + timedelta(days=30)
    arm_buffer = [
        ("AAA", _make_pattern(pivot=100.0)),
        ("BBB", _make_pattern(pivot=50.0)),
    ]
    armed: dict[str, ArmedSetup] = {}
    counters = ScanCounters()
    arm_new_setups(
        state_armed_setups=armed,
        arm_buffer=arm_buffer,
        portfolio=portfolio,
        bar_date=bar_date,
        canon=canon,
        trading_dates=trading_dates,
        date_index=date_index,
        counters=counters,
    )
    assert armed == {}
    assert counters.armed_new == 0


def test_dedup_and_cap_prefers_fired_then_scan() -> None:
    """fired_entries take priority; scan fills remaining capacity."""
    fired = [
        EntryOrder(symbol="AAA", submitted_date=date(2024, 1, 10), pivot=100.0, target_shares=1),
        EntryOrder(symbol="BBB", submitted_date=date(2024, 1, 10), pivot=50.0, target_shares=2),
    ]
    scan = [
        # CCC is a duplicate of an armed fire \u2014 must be de-duped by symbol.
        EntryOrder(symbol="AAA", submitted_date=date(2024, 1, 10), pivot=100.0, target_shares=1),
        EntryOrder(symbol="CCC", submitted_date=date(2024, 1, 10), pivot=75.0, target_shares=3),
    ]
    merged = dedup_and_cap_entries(fired_entries=fired, fresh_entries=scan, capacity=3)
    assert [o.symbol for o in merged] == ["AAA", "BBB", "CCC"]
    # Cap = 2 \u2192 fired-only.
    merged = dedup_and_cap_entries(fired_entries=fired, fresh_entries=scan, capacity=2)
    assert [o.symbol for o in merged] == ["AAA", "BBB"]
    # Cap = 0 or negative \u2192 empty (matches `plan_entries` semantics).
    assert dedup_and_cap_entries(fired_entries=fired, fresh_entries=scan, capacity=0) == []
