"""Momentum ATR trailing stop helper (Issue #56, Stage 2).

Pure functions — no engine / portfolio dependencies. The producer
:func:`atr_trail_exit_decision` answers a single question per position:

    Given (avg_entry_price, high_water_pct, last_close, atr_14) and
    a :class:`MomentumExitParams` config, what — if anything — is
    the right exit reason on today's close?

The cascade matches Issue #56 §Stage 2 verbatim:

1. **Hard floor** — close <= entry x (1 - hard_stop_pct) (default
   15%) — dedicated reason ``e1c.hard_floor``.
2. **Pre-unlock** — high_water has NOT touched +1R, stop sits at
   ``entry - initial_stop_atr_multiplier x ATR``. Reason
   ``e1c.atr_initial`` when triggered.
3. **Post-unlock** — high_water touched +1R, stop sits at
   ``high_water_price - atr_trail_multiplier x ATR``, never below
   the weighted-average entry price (so the position can lock in BE
   immediately on unlock). Reason ``e1c.atr_trail`` when triggered.

R — 1R — is defined as ``initial_stop_atr_multiplier x ATR /
avg_entry_price`` (Tharp). It is NOT the canon ``hard_stop_pct``;
PR50's e1b uses canon-R, PR56 uses ATR-R for Momentum only.

The wrapper helper :func:`momentum_atr_exit_orders` walks open
positions and emits (position, reason) tuples; the caller
(``plan_exits``) is responsible for turning each tuple into an
``ExitOrder``. Kept as a separate helper so the strategy
``plan_exits`` cascade contains a single one-line dispatch into this
module — keeps the canon-default code path byte-identical to
pre-PR56.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from canslim.strategy.portfolio import Portfolio, Position


@dataclass(frozen=True, slots=True)
class AtrExitDecision:
    """Output of one ATR-trail cascade evaluation."""

    triggered: bool
    reason: str
    stop_level: float


def atr_trail_exit_decision(  # noqa: PLR0911 -- each early return is a distinct exit-reason
    *,
    avg_entry_price: float,
    high_water_pct: float,
    last_close: float,
    atr_14: float | None,
    exit_mode: str,
    atr_trail_multiplier: float,
    atr_trail_unlock_at_r: float,
    initial_stop_atr_multiplier: float,
    hard_stop_pct: float,
) -> AtrExitDecision:
    """Compute the ATR-trail exit decision for one position.

    Returns ``triggered=False`` when no exit fires today. The exact
    cascade order (hard floor -> pre-unlock ATR stop -> post-unlock
    trail) follows Issue #56 §Stage 2.

    ``atr_14`` may be ``None`` (features cache miss); in that case we
    short-circuit ATR-based checks and rely on the hard floor only.
    This is the same graceful-fallback pattern used by every other
    feature-dependent gate in the codebase.
    """
    if avg_entry_price <= 0:
        return AtrExitDecision(triggered=False, reason="", stop_level=0.0)

    # 1. Hard floor — always evaluated, even outside atr_trail mode.
    hard_floor = avg_entry_price * (1.0 - hard_stop_pct)
    if last_close <= hard_floor:
        return AtrExitDecision(
            triggered=True,
            reason="e1c.hard_floor",
            stop_level=hard_floor,
        )

    if exit_mode != "atr_trail" or atr_14 is None or atr_14 <= 0:
        return AtrExitDecision(triggered=False, reason="", stop_level=0.0)

    # 2. Determine 1R in pct (Tharp) and whether the trail is unlocked.
    r_pct = initial_stop_atr_multiplier * atr_14 / avg_entry_price
    high_water_price = avg_entry_price * (1.0 + high_water_pct)
    unlocked = high_water_pct >= r_pct * atr_trail_unlock_at_r

    if not unlocked:
        # Pre-unlock — initial 2xATR stop.
        initial_stop = avg_entry_price - initial_stop_atr_multiplier * atr_14
        if last_close <= initial_stop:
            return AtrExitDecision(
                triggered=True,
                reason="e1c.atr_initial",
                stop_level=initial_stop,
            )
        return AtrExitDecision(triggered=False, reason="", stop_level=initial_stop)

    # 3. Post-unlock — 2.5xATR trail under high-water, clipped at BE.
    raw_trail = high_water_price - atr_trail_multiplier * atr_14
    trail_stop = max(raw_trail, avg_entry_price)
    if last_close <= trail_stop:
        return AtrExitDecision(
            triggered=True,
            reason="e1c.atr_trail",
            stop_level=trail_stop,
        )
    return AtrExitDecision(triggered=False, reason="", stop_level=trail_stop)


def momentum_atr_exit_orders(
    *,
    portfolio: Portfolio,
    bar_date: date,
    atr_by_symbol: dict[str, float | None],
    exit_mode: str,
    atr_trail_multiplier: float,
    atr_trail_unlock_at_r: float,
    initial_stop_atr_multiplier: float,
    hard_stop_pct: float,
) -> list[tuple[Position, str]]:
    """Walk open positions and emit (position, reason) tuples for exits.

    Wraps :func:`atr_trail_exit_decision` over the portfolio. The
    caller (``plan_exits``) is responsible for turning each tuple
    into an ``ExitOrder`` so we do not import the ExitOrder shape
    here (kept dependency-free).
    """
    out: list[tuple[Position, str]] = []
    for _, pos in portfolio.positions.items():
        atr = atr_by_symbol.get(pos.symbol)
        decision = atr_trail_exit_decision(
            avg_entry_price=pos.avg_entry_price,
            high_water_pct=pos.high_water_pct,
            last_close=pos.last_close,
            atr_14=atr,
            exit_mode=exit_mode,
            atr_trail_multiplier=atr_trail_multiplier,
            atr_trail_unlock_at_r=atr_trail_unlock_at_r,
            initial_stop_atr_multiplier=initial_stop_atr_multiplier,
            hard_stop_pct=hard_stop_pct,
        )
        if decision.triggered:
            out.append((pos, decision.reason))
    # ``bar_date`` is unused by the cascade itself — the caller wraps
    # it into the resulting ExitOrder. Documenting the kwarg up front
    # keeps the call-site readable.
    _ = bar_date
    return out


__all__ = [
    "AtrExitDecision",
    "atr_trail_exit_decision",
    "momentum_atr_exit_orders",
]
