"""Armed-setup watchdog for breakouts that lag pattern detection.

PR32b. See ``docs/pr32_armed_setup_design.md`` for the full architectural
write-up, decision log, and state-machine diagram.

Why this module exists
----------------------
``canslim.strategy.patterns.detect_*`` only fire when the chart looks
like a complete pattern at ``bar_date`` \u2014 in practice that means
``close <= right_wall`` (handle / base is still intact). The N2 gate
requires ``close > pivot * (1 + n2_pivot_buffer_pct)``. On any single
bar these two conditions are mutually exclusive: by construction we
cannot both "have a pattern today" and "have broken out today".

The Phase 4 N-split probe quantified the damage: in a kitchen-sink A4
backtest (IS 2020-01..2024-06, c1=0.15, a1_cagr=0.15, a3_roe=0.10,
rs_entry=80) we observed **fail_gates=74882, 0 trades** with **70% of
N-failures landing in n2** (close just below pivot). Real O'Neil
leaders (NVDA, CMG, DECK, URI, TTD, ALGN, GNRC, ...) sat 0.6%-2.5%
below pivot on bull dates and never fired.

The fix
-------
Decouple detection-day from fire-day with an explicit per-symbol state
machine:

  ARM        \u2014 detection day. Symbol passes alive+universe+RS+pattern+
                 C+A+N1 but fails N2. Pattern (pivot, right_wall) is
                 frozen as ``ArmedSetup`` for ``setup_window_days``
                 trading bars.
  FIRE       \u2014 later bar. Close finally breaks pivot AND S+I+M still
                 pass (volume, A/D, regime). An ``EntryOrder`` is
                 emitted and the setup leaves the dict.
  INVALIDATE \u2014 close drops more than ``setup_invalidation_pct`` below
                 pivot. The underlying pattern is broken; we drop.
  EXPIRE     \u2014 ``setup_window_days`` trading bars passed without firing.
                 The chart shape has decayed past usefulness.

C, A and L are **not** re-evaluated at fire time. C/A read fundamentals
that change quarterly \u2014 stable across a 10-bar window. L (RS rating)
is refreshed weekly and the symbol passed RS-entry at arm time; a brief
RS drop within 10 bars is acceptable noise vs. the cost of re-running
the full RS query at every fire candidate. Decision documented in
``docs/pr32_armed_setup_design.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from canslim._typing_helpers import to_float
from canslim.backtest.data_prep import SymbolBundle, latest_row_at, slice_to_date
from canslim.backtest.scan_counters import ScanCounters
from canslim.data.fundamentals import as_of as fundamentals_as_of
from canslim.strategy.ad_rating import snapshot_for as ad_snapshot_for
from canslim.strategy.canon_view import CanonView
from canslim.strategy.gates import EntryContext, evaluate_i, evaluate_s
from canslim.strategy.patterns import PatternMatch
from canslim.strategy.portfolio import Portfolio, position_size_shares
from canslim.strategy.rs_rating import RSTable
from canslim.strategy.strategy import EntryOrder


@dataclass(frozen=True, slots=True)
class ArmedSetup:
    """A near-miss N2 setup waiting for a breakout.

    All fields are immutable. The captured ``PatternMatch`` is the
    detector's verdict at arm time so a later breakout fires off the
    same geometry the pattern detector approved — even if today's bars
    no longer form a valid pattern by themselves.

    `pivot`, `right_wall`, and `pattern_name` are convenience copies of
    `pattern.pivot`, `pattern.right_wall`, and `pattern.pattern` for
    cheap access in hot paths; the dataclass is frozen so they stay in
    sync with the captured PatternMatch.
    """

    symbol: str
    pattern: PatternMatch  # detector output captured at arm time
    pivot: float  # PatternMatch.pivot, frozen
    right_wall: float  # PatternMatch.right_wall, frozen
    armed_on: date  # bar_date when the setup was armed
    expires_on: date  # last trading day on which fire may still occur
    invalidation_close: float  # close <= this triggers invalidation

    @property
    def pattern_name(self) -> str:
        """Convenience accessor for the pattern label."""
        return self.pattern.pattern


# ---------------------------------------------------------------------------
# Passive cleanup \u2014 expire & invalidate. Runs every bar (including
# regime-closed stretches) so the dict never holds stale entries.
# ---------------------------------------------------------------------------


def process_armed_setups_passive(
    *,
    state_armed_setups: dict[str, ArmedSetup],
    portfolio: Portfolio,
    bundles: dict[str, SymbolBundle],
    bar_date: date,
    counters: ScanCounters,
) -> None:
    """Drop expired / invalidated / no-longer-alive / held setups.

    Never emits orders. Mutates ``state_armed_setups`` in place. Designed
    to run every bar after warmup, including bars on which the M-gate is
    closed \u2014 otherwise a 200-bar 2022-style bear would carry stale
    setups all the way to recovery.

    Order of checks per setup:
      1. expiry  (bar_date > armed.expires_on)        -> drop, counter
      2. delisted (sym not in bundles[sym].alive_dates) -> silent drop
      3. now held (sym in portfolio.positions)         -> silent drop
      4. invalidated (today close <= invalidation_close) -> drop, counter

    Invalidation is checked AFTER side-conditions so a delisted-then-held
    symbol does not double-account. Expiry is checked first to avoid
    bumping the invalidation counter on an already-stale setup.
    """
    # Snapshot the items \u2014 we mutate the dict while iterating.
    for sym, armed in list(state_armed_setups.items()):
        if bar_date > armed.expires_on:
            del state_armed_setups[sym]
            counters.expired_armed += 1
            continue
        bundle = bundles.get(sym)
        if bundle is None or bar_date not in bundle.alive_dates:
            # Symbol delisted or absent on this trading day. Silent drop.
            del state_armed_setups[sym]
            continue
        if sym in portfolio.positions:
            # The symbol entered the book via an add-on, manual mark, or
            # a sibling scan. Either way it is no longer a candidate.
            del state_armed_setups[sym]
            continue
        row = latest_row_at(bundle, bar_date)
        if row is None:
            continue
        close_today = to_float(row["close"])
        if close_today <= armed.invalidation_close:
            del state_armed_setups[sym]
            counters.invalidated_armed += 1


# ---------------------------------------------------------------------------
# Active fire \u2014 only runs when M-gate is open and the portfolio has
# capacity. Emits EntryOrder instances; engine merges with scan results.
# ---------------------------------------------------------------------------


def process_armed_setups_fire(
    *,
    state_armed_setups: dict[str, ArmedSetup],
    portfolio: Portfolio,
    bundles: dict[str, SymbolBundle],
    cache_dir: Path,
    canon: CanonView,
    rs_table: RSTable,
    bar_date: date,
    equity_usd: float,
    counters: ScanCounters,
) -> list[EntryOrder]:
    """Emit EntryOrders for armed setups whose breakout fires today.

    Fire conditions (all required):
      * not held (handled by passive cleanup, defensive double-check here)
      * not blacklisted on this bar
      * bar_date <= armed.expires_on
      * today's close > armed.pivot * (1 + canon.n.pivot_buffer_pct)
      * S-gate passes (volume confirms breakout)
      * I-gate passes (A/D rating)

    C / A / L are intentionally skipped \u2014 see module docstring and
    `docs/pr32_armed_setup_design.md` for the rationale.
    """
    out: list[EntryOrder] = []
    for sym, armed in list(state_armed_setups.items()):
        # Defensive \u2014 passive cleanup should already have dropped these.
        if sym in portfolio.positions:
            continue
        if portfolio.is_blacklisted(sym, bar_date):
            continue
        if bar_date > armed.expires_on:
            continue
        bundle = bundles.get(sym)
        if bundle is None or bar_date not in bundle.alive_dates:
            continue
        row = latest_row_at(bundle, bar_date)
        if row is None:
            continue
        close_today = to_float(row["close"])
        trigger = armed.pivot * (1.0 + canon.n.pivot_buffer_pct)
        if close_today < trigger:
            continue

        # Build the EntryContext from today's bars for S- and I-gate.
        bars_sliced = slice_to_date(bundle, bar_date)
        fundamentals = fundamentals_as_of(cache_dir, sym, bar_date=bar_date)
        ad_snap = ad_snapshot_for(bundle.bars, bar_date)
        # Re-use the PatternMatch captured at arm time. S- and I-gates
        # do not read `ctx.pattern` (they only need bars + AD snapshot),
        # but we pass the captured match for symmetry with the scan
        # cascade and for any future gate that may want it.
        ctx = EntryContext(
            symbol=sym,
            bar_date=bar_date,
            bars_to_date=bars_sliced,
            fundamentals=fundamentals,
            rs_table=rs_table,
            ad_snapshot=ad_snap,
            pattern=armed.pattern,
            sector_top_ranked=None,
            cache_dir_for_fundamentals=cache_dir,
        )
        if not evaluate_s(ctx, canon).passed:
            continue
        if not evaluate_i(ctx, canon).passed:
            continue

        # Build the EntryOrder. The engine's `_dedup_and_cap_entries`
        # applies portfolio-level capacity \u2014 we just emit one per fire.
        target = position_size_shares(
            equity_usd=equity_usd,
            fill_price=armed.pivot,
            position_size_pct=canon.sizing.position_size_pct,
            initial_tranche_pct=canon.pyramiding.initial_tranche_pct,
        )
        if target <= 0:
            continue
        out.append(
            EntryOrder(
                symbol=sym,
                submitted_date=bar_date,
                pivot=armed.pivot,
                target_shares=target,
            )
        )
        del state_armed_setups[sym]
        counters.fired_armed += 1
    return out


# ---------------------------------------------------------------------------
# Arming \u2014 push new entries into the dict.
# ---------------------------------------------------------------------------


def arm_new_setups(
    *,
    state_armed_setups: dict[str, ArmedSetup],
    arm_buffer: list[tuple[str, PatternMatch]],
    portfolio: Portfolio,
    bar_date: date,
    canon: CanonView,
    trading_dates: list[date],
    date_index: dict[date, int],
    counters: ScanCounters,
) -> None:
    """Add new setups for each (symbol, pattern) in ``arm_buffer``.

    Skip rules (any one short-circuits):
      * symbol already armed
      * symbol already held by portfolio
      * symbol blacklisted on this bar
      * pattern.pivot non-positive (defensive; should not happen)

    ``expires_on`` is computed in trading bars. If the arm bar is within
    ``setup_window_days`` of the end of the calendar, we clamp to the
    final trading date \u2014 the setup will still get every remaining
    chance to fire.
    """
    idx = date_index.get(bar_date)
    if idx is None:
        # bar_date not in the window calendar; cannot arm. Defensive.
        return
    last_idx = len(trading_dates) - 1
    expiry_idx = min(idx + canon.n.setup_window_days, last_idx)
    expires_on = trading_dates[expiry_idx]
    invalidation_factor = 1.0 - canon.n.setup_invalidation_pct

    for sym, pattern in arm_buffer:
        if sym in state_armed_setups:
            continue
        if sym in portfolio.positions:
            continue
        if portfolio.is_blacklisted(sym, bar_date):
            continue
        if pattern.pivot <= 0:
            continue
        state_armed_setups[sym] = ArmedSetup(
            symbol=sym,
            pattern=pattern,
            pivot=pattern.pivot,
            right_wall=pattern.right_wall,
            armed_on=bar_date,
            expires_on=expires_on,
            invalidation_close=pattern.pivot * invalidation_factor,
        )
        counters.armed_new += 1


# ---------------------------------------------------------------------------
# Dedup + capacity cap. fired_armed first (older signals), then scan.
# ---------------------------------------------------------------------------


def dedup_and_cap_entries(
    *,
    fired_entries: list[EntryOrder],
    fresh_entries: list[EntryOrder],
    capacity: int,
) -> list[EntryOrder]:
    """Merge fired-from-armed first, then scan entries, capped at capacity.

    Within each bucket symbols are already de-duplicated (scan_candidates
    skips ``sym in portfolio.positions``; armed-fire deletes the dict
    entry on fire). Across buckets we de-dup on symbol with armed-first
    priority \u2014 the brief mandates "older signals get priority". If
    ``capacity <= 0`` an empty list is returned.
    """
    if capacity <= 0:
        return []
    seen: set[str] = set()
    merged: list[EntryOrder] = []
    for order in fired_entries:
        if order.symbol in seen:
            continue
        seen.add(order.symbol)
        merged.append(order)
        if len(merged) >= capacity:
            return merged
    for order in fresh_entries:
        if order.symbol in seen:
            continue
        seen.add(order.symbol)
        merged.append(order)
        if len(merged) >= capacity:
            return merged
    return merged


__all__ = [
    "ArmedSetup",
    "arm_new_setups",
    "dedup_and_cap_entries",
    "process_armed_setups_fire",
    "process_armed_setups_passive",
]
