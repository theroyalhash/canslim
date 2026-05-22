"""Entry composer + exit hierarchy + pyramiding orchestrator.

The engine calls:
  * `plan_entries(...)` once per bar after gates pass to size the initial
    tranche.
  * `plan_addons(...)` for each open position to fire pyramid add-ons.
  * `plan_exits(...)` to evaluate canon `e1..e8` for each open position.

All planners are pure functions over portfolio state + market snapshot
+ canon. They return `Order` objects that the engine fills on the NEXT
trading day's open (per PR13 fill semantics).

Canon exit hierarchy (`canon.exits.e1..e8`, numeric ID -> definition):
  e1 hard stop          -7% from weighted-avg entry on a daily close
  e2 trail              after +20%, close < 10WMA - 3% with vol confirm
  e3 partial profit     +20% within 15 days -> sell 50% (one-shot)
  e4 climax             >=3 of 5 climax signals
  e5 time stop          8 weeks (40 bars) without +20% -> close
  e6 regime exit        engine-level when M flips off (handled by engine)
  e7 earnings blackout  T-2 (skipped in PR13: no earnings calendar)
  e8 cooldown blacklist 30 days after a hard stop (handled by Portfolio)

Runtime evaluation order inside `plan_exits` (not the same as the
canonical numbering above; we evaluate the cheapest / highest-impact
checks first so a fast exit short-circuits the rest):

  1. e1 hard stop      (catastrophic loss, always wins)
  2. e3 partial profit (one-shot +20% lock; pre-empts trail/climax)
  3. e2 trail          (only meaningful once high_water >= 20%)
  4. e4 climax         (top-out detection)
  5. e5 time stop      (slow fail mode)

Each exit returns a distinct `reason` code so the metrics report can
attribute trade outcomes.

The canonical e1..e8 IDs are preserved in the `reason` strings even
when runtime order differs; downstream aggregations group by reason
prefix, not evaluation order.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

import polars as pl

from canslim._typing_helpers import to_float
from canslim.strategy.canon_view import CanonView
from canslim.strategy.portfolio import (
    Portfolio,
    Position,
    addon_size_shares,
    position_size_shares,
)

# PR56 — variant-gated helpers consumed via optional kwargs. The
# canon path never touches them (both kwargs default to ``None``).
from canslim.strategy.variants.momentum import MomentumExitParams
from canslim.strategy.variants.momentum_exit import momentum_atr_exit_orders
from canslim.strategy.variants.momentum_sector import (
    SectorCapConfig,
    filter_eligible_by_sector_cap,
)

logger = logging.getLogger(__name__)

# Trading-day windows used by exit and add-on checks.
_BARS_FOR_50D_AVG = 51  # need 50 prior bars + today
_BARS_FOR_10WMA = 50  # 10 weeks * 5 trading days
_CLIMAX_LOOKBACK_BARS = 11  # 10 history bars + today for the top check
_BARS_PER_WEEK = 5
_MAX_PYRAMID_ADDONS = 2  # canon pyramiding allows at most 2 add-ons
_MIN_BARS_FOR_DAILY_DELTA = 2  # need today + prior bar to diff


# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EntryOrder:
    """A planned initial-tranche entry (fills next bar's open)."""

    symbol: str
    submitted_date: date  # bar_date when the signal fired
    pivot: float
    target_shares: int  # tranche size (subject to engine's affordability check)


@dataclass(frozen=True, slots=True)
class AddOnOrder:
    """A planned pyramid add-on (fills next bar's open)."""

    symbol: str
    submitted_date: date
    pivot: float
    target_shares: int
    tranche_index: int  # 1 for add1, 2 for add2


@dataclass(frozen=True, slots=True)
class ExitOrder:
    """A planned exit (fills next bar's open).

    `fraction == 1.0` closes the position fully; `< 1.0` partials.
    """

    symbol: str
    submitted_date: date
    shares_to_sell: int
    # Exit-reason codes:
    # e1.hard_stop | e1b.breakeven_after_1r | e2.trail | e3.partial |
    # e4.climax | e5.time | e6.regime
    reason: str


# ---------------------------------------------------------------------------
# Entry composer
# ---------------------------------------------------------------------------


def plan_entries(
    *,
    portfolio: Portfolio,
    eligible: list[tuple[str, float]],  # (symbol, pivot) from passing gates
    bar_date: date,
    equity_usd: float,
    canon: CanonView,
    sector_cap: SectorCapConfig | None = None,
) -> list[EntryOrder]:
    """Plan initial-tranche entries respecting max-positions and blacklist.

    Inputs are already filtered through C/A/N/S/L/I + M gates upstream.
    We sort by pivot descending and fill capacity until `max_open_positions`
    is reached. Blacklisted symbols are skipped.

    PR56 — ``sector_cap`` is an optional Stage-3 (Issue #56) filter
    consumed only by the momentum variant. When ``None`` (the
    default) the function is byte-identical to its pre-PR56
    behaviour. When set, candidates whose industry group is already
    at the configured cap are dropped before the sort / capacity
    loop.
    """
    if not portfolio.regime_open_for_entries:
        return []
    capacity = canon.sizing.max_open_positions - portfolio.n_open()
    if capacity <= 0:
        return []
    if sector_cap is not None:
        eligible, _dropped = filter_eligible_by_sector_cap(
            eligible=eligible,
            portfolio=portfolio,
            config=sector_cap,
        )
    out: list[EntryOrder] = []
    # Prefer higher-pivot entries deterministically (also makes tests stable).
    for sym, pivot in sorted(eligible, key=lambda t: (-t[1], t[0])):
        sym_u = sym.upper()
        if sym_u in portfolio.positions:
            continue
        if portfolio.is_blacklisted(sym_u, bar_date):
            continue
        target = position_size_shares(
            equity_usd=equity_usd,
            fill_price=pivot,
            position_size_pct=canon.sizing.position_size_pct,
            initial_tranche_pct=canon.pyramiding.initial_tranche_pct,
        )
        if target <= 0:
            continue
        out.append(
            EntryOrder(symbol=sym_u, submitted_date=bar_date, pivot=pivot, target_shares=target)
        )
        if len(out) >= capacity:
            break
    return out


# ---------------------------------------------------------------------------
# Pyramiding
# ---------------------------------------------------------------------------


def plan_addons(  # noqa: PLR0912
    *,
    portfolio: Portfolio,
    bar_date: date,
    bars_by_symbol: dict[str, pl.DataFrame],
    equity_usd: float,
    canon: CanonView,
) -> list[AddOnOrder]:
    """Plan pyramid add-ons for positions still inside the add-on window.

    Rules (canon `pyramiding.*`):
      - within `max_days_from_entry` (5 days) of the entry bar
      - close >= pivot * (1 + add_N_trigger_above_pivot)
      - close <= pivot * (1 + max_extension_above_pivot) (don't chase)
      - addon volume >= 50d avg * min_addon_volume_vs_50d_avg
      - up to 2 add-ons total
    """
    out: list[AddOnOrder] = []
    for sym, pos in portfolio.positions.items():
        if pos.add_ons_taken >= _MAX_PYRAMID_ADDONS:
            continue
        if pos.bars_held > canon.pyramiding.max_days_from_entry:
            continue
        bars = bars_by_symbol.get(sym)
        if bars is None or bars.is_empty():
            continue
        close = to_float(bars["close"].tail(1).item())
        vol = to_float(bars["volume"].tail(1).item())
        if bars.height < _BARS_FOR_50D_AVG:
            continue
        avg_50d_vol = to_float(bars["volume"].tail(_BARS_FOR_50D_AVG).head(50).mean())
        if avg_50d_vol <= 0:
            continue
        if vol < canon.pyramiding.min_addon_volume_vs_50d_avg * avg_50d_vol:
            continue
        max_price = pos.pivot * (1.0 + canon.pyramiding.max_extension_above_pivot)
        if close > max_price:
            continue
        # Pick which add-on tier applies based on price level.
        if pos.add_ons_taken == 0:
            trigger = pos.pivot * (1.0 + canon.pyramiding.add1_trigger_above_pivot)
            if close < trigger:
                continue
            shares = addon_size_shares(
                equity_usd=equity_usd,
                fill_price=close,
                position_size_pct=canon.sizing.position_size_pct,
                addon_pct=canon.pyramiding.add1_pct,
            )
            tranche = 1
        else:
            trigger = pos.pivot * (1.0 + canon.pyramiding.add2_trigger_above_pivot)
            if close < trigger:
                continue
            shares = addon_size_shares(
                equity_usd=equity_usd,
                fill_price=close,
                position_size_pct=canon.sizing.position_size_pct,
                addon_pct=canon.pyramiding.add2_pct,
            )
            tranche = 2
        if shares <= 0:
            continue
        out.append(
            AddOnOrder(
                symbol=sym,
                submitted_date=bar_date,
                pivot=pos.pivot,
                target_shares=shares,
                tranche_index=tranche,
            )
        )
    return out


# ---------------------------------------------------------------------------
# Exit hierarchy
# ---------------------------------------------------------------------------


def plan_exits(  # noqa: PLR0912 -- exit cascade is intentionally linear; new branches are variant-gated
    *,
    portfolio: Portfolio,
    bar_date: date,
    bars_by_symbol: dict[str, pl.DataFrame],
    canon: CanonView,
    enable_breakeven_after_1r: bool = False,
    momentum_exit_params: MomentumExitParams | None = None,
    atr_by_symbol: dict[str, float | None] | None = None,
) -> list[ExitOrder]:
    """Walk e1..e5 (and e6 set externally by engine) for each open position.

    Returns one ExitOrder per position that hits an exit gate. e6 (regime)
    is handled at the engine level by closing positions in tranches over
    three sessions when M flips off — we surface it here as well if
    `portfolio.regime_open_for_entries=False`, but the engine remains the
    single source of truth for which fraction to close on which day.

    PR50 — ``enable_breakeven_after_1r`` is a variant-gated opt-in
    (default False). When True (set by engine for the breakout52w
    variant), an extra cascade step is inserted between e1 and e3:
    once the position's ``high_water_pct`` has touched +R (R =
    abs(canon.exits.hard_stop_pct)), any close back below the
    weighted-average entry price triggers ``e1b.breakeven_after_1r``.
    With the flag OFF the function is byte-identical to its pre-PR50
    behaviour — see test_canon_path_exits_byte_identical_when_flag_off.

    PR56 — ``momentum_exit_params`` + ``atr_by_symbol`` are variant-
    gated opt-ins consumed only by the momentum variant. When both
    are ``None`` (the default) the function is byte-identical to its
    pre-PR56 behaviour. When set, the entire canon e1..e5 cascade is
    REPLACED by the ATR trailing stop helper from
    ``canslim.strategy.variants.momentum_exit`` for the open positions
    the momentum variant owns. ``enable_breakeven_after_1r`` and
    ``momentum_exit_params`` are mutually exclusive in practice (a
    single strategy variant cannot enable both); the runtime ordering
    here puts the ATR path first so a misconfigured caller still gets
    deterministic behaviour.
    """
    # PR56 — momentum-owned ATR trailing exit path. The variant owns
    # the full per-position cascade, so we short-circuit the canon
    # e1..e5 hierarchy and return ATR-driven ExitOrders directly.
    if momentum_exit_params is not None:
        atr_map = atr_by_symbol if atr_by_symbol is not None else {}
        atr_decisions = momentum_atr_exit_orders(
            portfolio=portfolio,
            bar_date=bar_date,
            atr_by_symbol=atr_map,
            exit_mode=momentum_exit_params.exit_mode,
            atr_trail_multiplier=momentum_exit_params.atr_trail_multiplier,
            atr_trail_unlock_at_r=momentum_exit_params.atr_trail_unlock_at_r,
            initial_stop_atr_multiplier=momentum_exit_params.initial_stop_atr_multiplier,
            hard_stop_pct=momentum_exit_params.hard_stop_pct,
        )
        return [
            _full_exit(pos.symbol, bar_date, pos.shares, reason) for pos, reason in atr_decisions
        ]

    out: list[ExitOrder] = []
    for sym, pos in list(portfolio.positions.items()):
        bars = bars_by_symbol.get(sym)
        if bars is None or bars.is_empty():
            continue
        close = to_float(bars["close"].tail(1).item())
        if close <= 0:
            continue
        ret_pct = close / pos.avg_entry_price - 1.0 if pos.avg_entry_price > 0 else 0.0

        # e1 hard stop -7% from weighted-avg entry on a daily close.
        if ret_pct <= canon.exits.hard_stop_pct:
            out.append(_full_exit(sym, bar_date, pos.shares, "e1.hard_stop"))
            continue

        # PR50 e1b breakeven-after-1R — variant-gated opt-in. When the
        # position has previously touched +R high-water (R = canon hard
        # stop magnitude, typically 7%) AND the current close is back
        # at or below the weighted-average entry price, exit at BE.
        # The check intentionally lives AFTER e1 so a fast retrace
        # through both -R and BE still records as hard_stop (the more
        # severe loss); and BEFORE e3 so the BE exit pre-empts a
        # partial-profit booking that no longer makes sense.
        if enable_breakeven_after_1r:
            r_magnitude = abs(canon.exits.hard_stop_pct)
            if pos.high_water_pct >= r_magnitude and ret_pct <= 0.0:
                out.append(_full_exit(sym, bar_date, pos.shares, "e1b.breakeven_after_1r"))
                continue

        # e3 partial profit +20% within 15 days (one-shot).
        if (
            not pos.partial_profit_taken
            and ret_pct >= canon.exits.partial_profit_gain
            and pos.bars_held <= canon.exits.partial_profit_max_days
        ):
            partial = int(pos.shares * canon.exits.partial_profit_fraction)
            if partial > 0:
                out.append(
                    ExitOrder(
                        symbol=sym,
                        submitted_date=bar_date,
                        shares_to_sell=partial,
                        reason="e3.partial",
                    )
                )
                continue

        # e2 trail: once +20%, close < 10WMA - 3% with vol confirm.
        if pos.high_water_pct >= canon.exits.trail_activation_gain:
            wma_10 = _ten_week_moving_average(bars)
            if wma_10 is not None:
                trail = wma_10 * (1.0 - canon.exits.trail_buffer)
                if close < trail:
                    vol_today = to_float(bars["volume"].tail(1).item())
                    avg_50d_vol = to_float(bars["volume"].tail(_BARS_FOR_50D_AVG).head(50).mean())
                    if (
                        avg_50d_vol > 0
                        and vol_today >= canon.exits.trail_volume_confirm_multiplier * avg_50d_vol
                    ):
                        out.append(_full_exit(sym, bar_date, pos.shares, "e2.trail"))
                        continue

        # e4 climax: simplified signal — single-day gain >= 25% on volume >= 2x.
        climax = _climax_signals(bars, canon)
        if climax >= canon.exits.climax_min_signals:
            out.append(_full_exit(sym, bar_date, pos.shares, "e4.climax"))
            continue

        # e5 time stop: `time_stop_weeks` (8) weeks without +20%.
        if (
            pos.bars_held >= canon.exits.time_stop_weeks * _BARS_PER_WEEK
            and pos.high_water_pct < canon.exits.partial_profit_gain
        ):
            out.append(_full_exit(sym, bar_date, pos.shares, "e5.time"))
            continue

        # e7 earnings blackout — no earnings calendar in PR13.
        # (No-op; the audit log notes earnings blackout as a deferred gap.)

    return out


def _full_exit(symbol: str, bar_date: date, shares: int, reason: str) -> ExitOrder:
    return ExitOrder(symbol=symbol, submitted_date=bar_date, shares_to_sell=shares, reason=reason)


def _ten_week_moving_average(bars: pl.DataFrame) -> float | None:
    """10-week SMA = 50 trading-day SMA. Returns None when insufficient bars."""
    if bars.height < _BARS_FOR_10WMA:
        return None
    avg = bars["close"].tail(_BARS_FOR_10WMA).mean()
    return to_float(avg) if avg is not None else None


def _climax_signals(bars: pl.DataFrame, canon: CanonView) -> int:
    """Count e4 climax signals on the latest bar.

    PR13 implements a conservative subset (book canon enumerates 5):
      * single-day gain >= e4_climax_single_day_gain
      * single-day volume >= e4_climax_single_day_volume_mult * 50d avg
      * highest close in the last 10 bars (parabolic top check)
    """
    if bars.height < _BARS_FOR_50D_AVG:
        return 0
    closes = bars["close"].tail(_CLIMAX_LOOKBACK_BARS).to_list()
    vols = bars["volume"].tail(_BARS_FOR_50D_AVG).to_list()
    if len(closes) < _MIN_BARS_FOR_DAILY_DELTA or len(vols) < _BARS_FOR_50D_AVG:
        return 0
    prev_close = float(closes[-2])
    today_close = float(closes[-1])
    if prev_close <= 0 or today_close <= 0:
        return 0
    gain = today_close / prev_close - 1.0
    today_vol = float(vols[-1])
    avg_50d_vol = float(sum(vols[:-1]) / 50.0)
    signals = 0
    if gain >= canon.exits.climax_single_day_gain:
        signals += 1
    if avg_50d_vol > 0 and today_vol >= canon.exits.climax_single_day_volume_mult * avg_50d_vol:
        signals += 1
    if today_close == max(float(x) for x in closes):
        signals += 1
    return signals


# ---------------------------------------------------------------------------
# Regime exit (e6) — engine helper
# ---------------------------------------------------------------------------


REGIME_EXIT_TRANCHES = 3  # canon implies "close over 3 sessions"


def plan_regime_exit(
    *,
    portfolio: Portfolio,
    bar_date: date,
    session_index: int,  # 0, 1, 2 across the three closing sessions
) -> list[ExitOrder]:
    """When M flips off, close all positions in three equal tranches.

    Engine sets `portfolio.regime_open_for_entries=False` and counts
    sessions 0, 1, 2 (`session_index`). Each call closes a 1/3 slice of
    the remaining shares per position, rounded down. The final session
    (session_index == REGIME_EXIT_TRANCHES - 1) closes everything left.
    """
    out: list[ExitOrder] = []
    for sym, pos in portfolio.positions.items():
        if pos.shares <= 0:
            continue
        if session_index >= REGIME_EXIT_TRANCHES - 1:
            shares_to_sell = pos.shares
        else:
            remaining_sessions = REGIME_EXIT_TRANCHES - session_index
            shares_to_sell = max(1, pos.shares // remaining_sessions)
        out.append(_full_exit(sym, bar_date, shares_to_sell, "e6.regime"))
    return out


def update_position_tracking(position: Position, bar_close: float) -> None:
    """Engine helper: bump high-water and increment bars_held + last_close."""
    position.last_close = bar_close
    position.bars_held += 1
    if position.avg_entry_price > 0:
        ret = bar_close / position.avg_entry_price - 1.0
        position.high_water_pct = max(position.high_water_pct, ret)


__all__ = [
    "REGIME_EXIT_TRANCHES",
    "AddOnOrder",
    "EntryOrder",
    "ExitOrder",
    "plan_addons",
    "plan_entries",
    "plan_exits",
    "plan_regime_exit",
    "update_position_tracking",
]
