"""Event-driven backtest engine — top-level orchestrator.

Single-pass bar-by-bar loop over a date range:

  1. Process pending fills from the prior bar at today's open.
  2. Mark every open position to today's close.
  3. Compute M-gate state from SPY; transition into/out of regime exit.
  4. If past warmup: refresh weekly RS table on Fridays; plan exits,
     add-ons, and entries.
  5. Queue orders to fill at the NEXT bar's open.

Warmup window: 252 trading bars covers the 200-SMA and the 12-month RS
lookback. The engine iterates from `start_date` but suppresses entry
signals until `start_date + 252 trading bars`. Trades opened inside
warmup would not have stable indicators.

Universe membership at bar_date is determined by the symbol's bars
cache: a symbol is alive at `bar_date` iff its parquet contains a row
for that date. We index those dates into a set per symbol at engine
init for O(1) lookups.

This file is the top-level driver. Heavy machinery lives in:
  * `engine_fills.py` \u2014 cost-aware fill execution
  * `engine_scan.py`  \u2014 cheap-then-expensive candidate gate pipeline
  * `data_prep.py`    \u2014 universe-alive index + rolling indicator series
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl

from canslim._typing_helpers import to_float
from canslim.backtest.armed_setups import (
    ArmedSetup,
    arm_new_setups,
    dedup_and_cap_entries,
    process_armed_setups_fire,
    process_armed_setups_passive,
)
from canslim.backtest.data_prep import (
    SymbolBundle,
    alive_symbols_on,
    closes_by_symbol,
    latest_row_at,
    prepare_symbol,
    slice_to_date,
)
from canslim.backtest.engine_fills import fill_pending
from canslim.backtest.engine_scan import scan_candidates
from canslim.backtest.probe_ca_fails import CAFailSink
from canslim.backtest.progress import ProgressReporter
from canslim.backtest.scan_counters import ScanCounters, summary_lines
from canslim.data.bars import load_bars
from canslim.strategy.canon_view import CanonView
from canslim.strategy.market_state import compute_market_state, snapshot_for
from canslim.strategy.patterns import PatternMatch
from canslim.strategy.portfolio import Portfolio
from canslim.strategy.rs_rating import (
    RSTable,
    compute_rs_table,
    should_recompute,
)
from canslim.strategy.strategy import (
    AddOnOrder,
    EntryOrder,
    ExitOrder,
    plan_addons,
    plan_entries,
    plan_exits,
    plan_regime_exit,
    update_position_tracking,
)
from canslim.strategy.variants import StrategyVariant
from canslim.universe.runtime_filter import UniverseFilterFn

if TYPE_CHECKING:
    # PR56 — only referenced by EngineConfig field annotations and
    # the plan_exits ATR pre-compute branch. Keeping the import
    # behind TYPE_CHECKING avoids importing the variant module on
    # every canon run.
    from canslim.strategy.variants.momentum import MomentumExitParams
    from canslim.strategy.variants.momentum_sector import SectorCapConfig

logger = logging.getLogger(__name__)


SPY_SYMBOL = "SPY"
WARMUP_TRADING_DAYS = 252  # max(SMA200, RS 252m) for stable indicators
REGIME_EXIT_SESSIONS = 3


@dataclass(slots=True)
class EngineConfig:
    """Run-level configuration.

    `window_name` and `progress_every` enable the per-bar stdout progress
    logger (see `backtest.progress`). Both default to off so existing
    callers and tests stay silent.
    """

    cache_dir: Path
    start_date: date
    end_date: date
    starting_equity: float
    canon: CanonView
    symbols: list[str]
    window_name: str = ""
    progress_every: int = 0
    # Issue #38 probe — optional C/A fail-reason sink. When non-None,
    # scan_candidates streams every C / A gate failure tuple here.
    # Lifecycle (open + close) is owned by the caller (run_backtest
    # CLI wrapper); engine treats it as a write-only handle.
    ca_fail_sink: CAFailSink | None = None
    # Issue #44 Gap 1 — pluggable strategy variant. ``None`` resolves
    # to the module-level ``CanonStrategy()`` singleton inside
    # ``scan_candidates`` so the default path is byte-identical to
    # pre-PR44 behaviour.
    strategy_variant: StrategyVariant | None = None
    # Issue #44 Gap 2 — PIT universe filter. ``None`` skips the
    # filter branch in ``scan_candidates`` entirely.
    universe_filter: UniverseFilterFn | None = None
    # Issue #50 — variant-gated breakeven-after-1R exit flag. Default
    # False to keep the canon plan_exits cascade byte-identical; the
    # CLI / breakout52w variant flips it on.
    enable_breakeven_after_1r: bool = False
    # Issue #56 (PR56) — variant-gated exit + sector-cap kwargs for
    # the momentum variant. All three default to ``None`` so canon /
    # SEPA / breakout52w runs see no change in behaviour.
    momentum_exit_params: MomentumExitParams | None = None
    momentum_sector_cap: SectorCapConfig | None = None


@dataclass(slots=True)
class EngineState:
    """Mutable per-bar state retained across the loop."""

    portfolio: Portfolio
    pending_entries: list[EntryOrder] = field(default_factory=list)
    pending_addons: list[AddOnOrder] = field(default_factory=list)
    pending_exits: list[ExitOrder] = field(default_factory=list)
    equity_curve: list[tuple[date, float]] = field(default_factory=list)
    regime_exit_session: int = 0
    regime_was_open: bool = True
    last_rs_date: date | None = None
    rs_table: RSTable = field(
        default_factory=lambda: RSTable(bar_date=date.today(), rs_by_symbol={})
    )
    audit_lines: list[str] = field(default_factory=list)
    last_candidates_count: int = 0
    # PR31 — running window-level total of the per-bar funnel counters.
    # ``_step`` allocates a fresh ScanCounters each bar, appends its
    # rendered line to ``audit_lines``, and folds it into this total
    # before discarding it. ``run_engine`` emits the summary lines.
    scan_funnel_total: ScanCounters = field(default_factory=ScanCounters)
    n_scan_bars: int = 0
    # PR32b — Armed Setup Watchdog state. ``armed_setups`` holds the
    # live near-miss-N2 dict. ``trading_dates`` and ``date_index`` are
    # populated once in ``run_engine`` after `_build_calendar` so the
    # arm/expire logic can compute expiry in trading bars (not calendar
    # days). ``_step`` reads them via ``state``.
    armed_setups: dict[str, ArmedSetup] = field(default_factory=dict)
    trading_dates: list[date] = field(default_factory=list)
    date_index: dict[date, int] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Top-level driver
# ---------------------------------------------------------------------------


def run_engine(
    config: EngineConfig,
) -> tuple[Portfolio, list[tuple[date, float]], list[str]]:
    """Run the engine end-to-end. Returns (portfolio, equity_curve, audit)."""
    spy_state = _load_spy_market_state(config)
    bundles = _load_universe_bundles(config)
    trading_dates, effective_start = _build_calendar(spy_state, config)

    state = EngineState(
        portfolio=Portfolio(starting_cash=config.starting_equity, cash=config.starting_equity)
    )
    state.audit_lines.append(
        f"engine_start dates={trading_dates[0]}..{trading_dates[-1]} "
        f"n_bars={len(trading_dates)} effective_signal_start={effective_start} "
        f"warmup_bars={WARMUP_TRADING_DAYS} n_symbols={len(bundles)}"
    )

    closes_map = closes_by_symbol(bundles)
    # PR32b — hand the calendar to EngineState so the watchdog can
    # compute expiry in trading bars without re-reading SPY.
    state.trading_dates = trading_dates
    state.date_index = {d: i for i, d in enumerate(trading_dates)}
    reporter = ProgressReporter(
        window_name=config.window_name,
        total_bars=len(trading_dates),
        progress_every=config.progress_every,
    )
    reporter.start_banner(trading_dates[0], trading_dates[-1])
    for i, bar_date in enumerate(trading_dates, start=1):
        _step(
            bar_date=bar_date,
            config=config,
            state=state,
            bundles=bundles,
            spy_state=spy_state,
            closes_map=closes_map,
            effective_start=effective_start,
        )
        reporter.maybe_log(
            i,
            n_positions=len(state.portfolio.positions),
            n_candidates=state.last_candidates_count,
        )

    # Window-level scan-funnel summary (PR31). Emitted before the
    # engine_end line so the per-bar lines, summary, and engine_end
    # form a tidy block at the tail of the audit log.
    summary_head, summary_breakdown = summary_lines(
        label=config.window_name or "unnamed",
        n_bars=state.n_scan_bars,
        totals=state.scan_funnel_total,
    )
    state.audit_lines.append(summary_head)
    state.audit_lines.append(summary_breakdown)

    state.audit_lines.append(
        f"engine_end equity={state.portfolio.equity():.2f} "
        f"n_open={state.portfolio.n_open()} "
        f"n_closed={len(state.portfolio.closed_trades)}"
    )
    reporter.end_banner(
        n_trades=len(state.portfolio.closed_trades),
        final_equity=state.portfolio.equity(),
    )
    return state.portfolio, state.equity_curve, state.audit_lines


# ---------------------------------------------------------------------------
# Init helpers
# ---------------------------------------------------------------------------


def _load_spy_market_state(config: EngineConfig) -> pl.DataFrame:
    spy_bars = load_bars(config.cache_dir, SPY_SYMBOL)
    if spy_bars.is_empty():
        raise RuntimeError("SPY bars cache empty: cannot compute M-gate")
    return compute_market_state(
        spy_bars,
        sma_period=config.canon.m.spy_sma_period,
        dd_drop_threshold=config.canon.m.dd_min_drop,
        dd_window=config.canon.m.dd_window_days,
        dd_max_for_pass=config.canon.m.dd_threshold,
    )


def _load_universe_bundles(config: EngineConfig) -> dict[str, SymbolBundle]:
    bundles: dict[str, SymbolBundle] = {}
    for sym in config.symbols:
        if sym.upper() == SPY_SYMBOL:
            continue
        bundle = prepare_symbol(
            config.cache_dir,
            sym,
            ad_window=config.canon.i.ad_window_days,
            ad_min_ratio=config.canon.i.ad_min_ratio,
        )
        if bundle is not None:
            bundles[sym.upper()] = bundle
    if not bundles:
        raise RuntimeError("No symbol bars loaded \u2014 universe is empty")
    return bundles


def _build_calendar(spy_state: pl.DataFrame, config: EngineConfig) -> tuple[list[date], date]:
    trading_dates: list[date] = spy_state.filter(
        (pl.col("bar_date") >= config.start_date) & (pl.col("bar_date") <= config.end_date)
    )["bar_date"].to_list()
    if not trading_dates:
        raise RuntimeError("No SPY trading dates in requested window")
    effective_start = (
        trading_dates[WARMUP_TRADING_DAYS]
        if len(trading_dates) > WARMUP_TRADING_DAYS
        else config.end_date
    )
    return trading_dates, effective_start


# ---------------------------------------------------------------------------
# Per-bar step
# ---------------------------------------------------------------------------


def _step(  # noqa: PLR0912, PLR0915 -- per-bar orchestrator; PR56 ATR/sector hooks add 2 branches
    *,
    bar_date: date,
    config: EngineConfig,
    state: EngineState,
    bundles: dict[str, SymbolBundle],
    spy_state: pl.DataFrame,
    closes_map: dict[str, pl.DataFrame],
    effective_start: date,
) -> None:
    """Execute one trading-day iteration of the engine loop."""
    # A. Process pending orders from the prior bar at today's open price.
    fill_pending(bar_date=bar_date, state=state, bundles=bundles, canon=config.canon)

    # B. Mark-to-market open positions on today's close.
    for sym, pos in list(state.portfolio.positions.items()):
        row = latest_row_at(bundles[sym], bar_date) if sym in bundles else None
        if row is None:
            continue
        close = to_float(row["close"])
        update_position_tracking(pos, close)

    # C. M-gate.
    m_snap = snapshot_for(spy_state, bar_date)
    if m_snap is None:
        return

    regime_open_now = m_snap.allow_new_entries
    state.portfolio.remove_expired_blacklist(bar_date)
    _handle_regime_transition(regime_open_now=regime_open_now, state=state, bar_date=bar_date)

    # D. Record equity curve for metrics.
    state.equity_curve.append((bar_date, state.portfolio.equity()))

    # E. Suppress all signal logic during warmup.
    if bar_date < effective_start:
        return

    # PR32b — per-bar counter is built early so the armed-setup
    # watchdog can bump expired_armed / invalidated_armed even when the
    # M-gate is closed and the scan never runs.
    bar_counters = ScanCounters()

    # E2. Passive cleanup of armed setups (runs every bar after warmup,
    # including regime-closed bars — a 200-bar 2022-style bear must not
    # carry stale setups to the recovery).
    process_armed_setups_passive(
        state_armed_setups=state.armed_setups,
        portfolio=state.portfolio,
        bundles=bundles,
        bar_date=bar_date,
        counters=bar_counters,
    )

    # F. Plan exits first. PR56 — when ``momentum_exit_params`` is
    # set, pre-compute ATR(14) per open position from the features
    # cache so plan_exits can drive the ATR trailing cascade.
    atr_by_symbol: dict[str, float | None] | None = None
    if config.momentum_exit_params is not None:
        from canslim.backtest.features_cache import features_as_of

        atr_by_symbol = {}
        for sym in state.portfolio.positions:
            feat = features_as_of(config.cache_dir, sym, bar_date=bar_date)
            if feat is None:
                atr_by_symbol[sym] = None
                continue
            atr_val = feat.get("atr_14")
            atr_by_symbol[sym] = None if atr_val is None else float(atr_val)
    exits = plan_exits(
        portfolio=state.portfolio,
        bar_date=bar_date,
        bars_by_symbol={
            sym: slice_to_date(bundles[sym], bar_date)
            for sym in state.portfolio.positions
            if sym in bundles
        },
        canon=config.canon,
        enable_breakeven_after_1r=config.enable_breakeven_after_1r,
        momentum_exit_params=config.momentum_exit_params,
        atr_by_symbol=atr_by_symbol,
    )
    state.pending_exits.extend(exits)

    if not regime_open_now:
        # PR32b — persist counters even when the bar ends here so the
        # audit log shows expire/invalidate activity in regime-closed
        # stretches. We do NOT bump n_scan_bars (no scan ran).
        if _has_watchdog_activity(bar_counters):
            state.audit_lines.append(bar_counters.to_audit_line(bar_date))
            state.scan_funnel_total.add(bar_counters)
        return

    # G. RS table refresh (weekly).
    if should_recompute(state.last_rs_date, bar_date):
        alive = alive_symbols_on(bundles, bar_date)
        rs_input = {sym: closes_map[sym] for sym in alive if sym in closes_map}
        state.rs_table = compute_rs_table(
            rs_input,
            bar_date,
            w3m=config.canon.l_.weight_3m,
            w6m=config.canon.l_.weight_6m,
            w9m=config.canon.l_.weight_9m,
            w12m=config.canon.l_.weight_12m,
        )
        state.last_rs_date = bar_date

    # H. Plan add-ons for open positions.
    addons = plan_addons(
        portfolio=state.portfolio,
        bar_date=bar_date,
        bars_by_symbol={
            sym: slice_to_date(bundles[sym], bar_date)
            for sym in state.portfolio.positions
            if sym in bundles
        },
        equity_usd=state.portfolio.equity(),
        canon=config.canon,
    )
    state.pending_addons.extend(addons)

    # I. Scan + arm + fire.
    if state.portfolio.can_open(config.canon.sizing.max_open_positions):
        # I.1 — fire armed setups first; older signals get capacity priority.
        fired_entries = process_armed_setups_fire(
            state_armed_setups=state.armed_setups,
            portfolio=state.portfolio,
            bundles=bundles,
            cache_dir=config.cache_dir,
            canon=config.canon,
            rs_table=state.rs_table,
            bar_date=bar_date,
            equity_usd=state.portfolio.equity(),
            counters=bar_counters,
        )
        # I.2 — scan for fresh entries and collect arm candidates.
        arm_buffer: list[tuple[str, PatternMatch]] = []
        candidates = scan_candidates(
            bar_date=bar_date,
            cache_dir=config.cache_dir,
            canon=config.canon,
            portfolio=state.portfolio,
            bundles=bundles,
            rs_table=state.rs_table,
            counters=bar_counters,
            arm_buffer=arm_buffer,
            ca_fail_sink=config.ca_fail_sink,
            window_label=config.window_name,
            strategy_variant=config.strategy_variant,
            universe_filter=config.universe_filter,
        )
        # I.3 — a symbol that fully passed gates in scan_candidates can
        # have a stale armed_setups entry from an earlier bar. Drop it so
        # the watchdog dict stays a strict subset of "near-miss only".
        for sym, _ in candidates:
            state.armed_setups.pop(sym, None)
        # I.4 — arm fresh near-miss setups (the helper handles dedup
        # against already-armed, already-held, and blacklisted).
        arm_new_setups(
            state_armed_setups=state.armed_setups,
            arm_buffer=arm_buffer,
            portfolio=state.portfolio,
            bar_date=bar_date,
            canon=config.canon,
            trading_dates=state.trading_dates,
            date_index=state.date_index,
            counters=bar_counters,
        )
        # I.5 — plan fresh entries via the existing strategy module,
        # then merge fired-from-armed first and cap at portfolio capacity.
        fresh_entries = plan_entries(
            portfolio=state.portfolio,
            eligible=candidates,
            bar_date=bar_date,
            equity_usd=state.portfolio.equity(),
            canon=config.canon,
            sector_cap=config.momentum_sector_cap,
        )
        capacity = config.canon.sizing.max_open_positions - state.portfolio.n_open()
        merged = dedup_and_cap_entries(
            fired_entries=fired_entries,
            fresh_entries=fresh_entries,
            capacity=capacity,
        )
        state.pending_entries.extend(merged)
        state.last_candidates_count = len(candidates)
        state.audit_lines.append(bar_counters.to_audit_line(bar_date))
        state.scan_funnel_total.add(bar_counters)
        state.n_scan_bars += 1
    else:
        # No capacity for scan; persist passive-cleanup activity if any.
        state.last_candidates_count = 0
        if _has_watchdog_activity(bar_counters):
            state.audit_lines.append(bar_counters.to_audit_line(bar_date))
            state.scan_funnel_total.add(bar_counters)


def _has_watchdog_activity(counters: ScanCounters) -> bool:
    """True if the watchdog touched the dict this bar.

    Used by ``_step`` to decide whether to persist a per-bar audit line
    on bars where the entry scan did NOT run (regime-closed or no
    portfolio capacity). Without this gate, the audit log would carry
    one empty `scan_funnel bar=...` per bar of a long bear market.
    """
    return (
        counters.armed_new > 0
        or counters.fired_armed > 0
        or counters.expired_armed > 0
        or counters.invalidated_armed > 0
    )


# ---------------------------------------------------------------------------
# Regime transition (e6)
# ---------------------------------------------------------------------------


def _handle_regime_transition(
    *,
    regime_open_now: bool,
    state: EngineState,
    bar_date: date,
) -> None:
    """Flip the regime flag and plan the 3-session exit when regime closes."""
    if state.regime_was_open and not regime_open_now:
        state.portfolio.regime_open_for_entries = False
        state.regime_exit_session = 0
    if not regime_open_now and state.regime_exit_session < REGIME_EXIT_SESSIONS:
        regime_exits = plan_regime_exit(
            portfolio=state.portfolio,
            bar_date=bar_date,
            session_index=state.regime_exit_session,
        )
        state.pending_exits.extend(regime_exits)
        state.regime_exit_session += 1
    if regime_open_now and not state.regime_was_open:
        state.portfolio.regime_open_for_entries = True
        state.regime_exit_session = 0
    state.regime_was_open = regime_open_now


__all__ = [
    "REGIME_EXIT_SESSIONS",
    "SPY_SYMBOL",
    "WARMUP_TRADING_DAYS",
    "EngineConfig",
    "EngineState",
    "run_engine",
]
