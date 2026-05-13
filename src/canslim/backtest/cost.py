"""Backtest cost model: commission + market-cap-tiered slippage.

Canon source (`costs.*`):
  - `commission_per_share_usd` — $0.0005/share (Alpaca-free + cushion)
  - `slippage_bps.large_cap_min/max` — 2..5 bps (mcap > $50B)
  - `slippage_bps.mid_cap_min/max`   — 5..15 bps ($5B..$50B)
  - `slippage_bps.small_cap_min/max` — 15..40 bps ($300M..$5B)

Fill semantics (PR13 design): orders are submitted at bar `t` close and
fill at bar `t+1` open. Slippage is applied as the tier MIDPOINT in
basis points (1 bp = 0.0001). Buys add slippage to the fill; sells
subtract. Commission is a flat per-share charge applied to both sides.

The slippage tier is picked from the symbol's PIT market cap on the
submission day. When mcap is missing the engine falls back to the
small-cap tier as a conservative upper bound.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from canslim.strategy.canon_view import CanonView

Side = Literal["buy", "sell"]


@dataclass(frozen=True, slots=True)
class FillResult:
    """A modelled fill: effective price (after slippage) + commission usd."""

    effective_price: float
    commission_usd: float
    slippage_bps: int
    notional_usd: float  # shares * effective_price (gross of commission)


def tier_bps_midpoint(market_cap_usd: float | None, canon: CanonView) -> int:
    """Pick the tier midpoint (in bps) for `market_cap_usd`.

    Mid-point keeps cost-model deterministic; randomising bps within tier
    would make backtests non-reproducible without an explicit seed (which
    we deliberately avoid — single-pass run is the canon).

    Fallback: missing or non-positive mcap -> small-cap tier (upper bound
    on transaction cost is the safer assumption).
    """
    co = canon.costs
    if market_cap_usd is None or market_cap_usd <= 0:
        return (co.small_cap_min_bps + co.small_cap_max_bps) // 2
    if market_cap_usd >= co.large_cap_threshold_usd:
        return (co.large_cap_min_bps + co.large_cap_max_bps) // 2
    if market_cap_usd >= co.small_cap_threshold_usd:
        return (co.mid_cap_min_bps + co.mid_cap_max_bps) // 2
    return (co.small_cap_min_bps + co.small_cap_max_bps) // 2


def apply_slippage(
    *,
    raw_price: float,
    side: Side,
    slippage_bps: int,
) -> float:
    """Return the effective fill price after slippage.

    Buys pay the offer (raw_price + slippage). Sells receive the bid
    (raw_price - slippage). 1 bp = 0.0001.
    """
    if raw_price <= 0:
        return raw_price
    mult = 1.0 + slippage_bps * 0.0001
    if side == "buy":
        return raw_price * mult
    return raw_price / mult


def fill_at(
    *,
    raw_price: float,
    shares: int,
    side: Side,
    market_cap_usd: float | None,
    canon: CanonView,
) -> FillResult:
    """Model a single fill at the bar's open price.

    Returns the effective fill price, commission, slippage used, and
    notional. Engine consumes these to update cash and position state.
    """
    bps = tier_bps_midpoint(market_cap_usd, canon)
    eff = apply_slippage(raw_price=raw_price, side=side, slippage_bps=bps)
    commission = canon.costs.commission_per_share_usd * abs(shares)
    notional = eff * shares
    return FillResult(
        effective_price=eff,
        commission_usd=commission,
        slippage_bps=bps,
        notional_usd=notional,
    )


def buy_cash_required(
    *,
    raw_price: float,
    shares: int,
    market_cap_usd: float | None,
    canon: CanonView,
) -> tuple[float, FillResult]:
    """Total cash needed to buy `shares` (eff_price*shares + commission)."""
    fill = fill_at(
        raw_price=raw_price,
        shares=shares,
        side="buy",
        market_cap_usd=market_cap_usd,
        canon=canon,
    )
    return fill.notional_usd + fill.commission_usd, fill


def sell_cash_received(
    *,
    raw_price: float,
    shares: int,
    market_cap_usd: float | None,
    canon: CanonView,
) -> tuple[float, FillResult]:
    """Net cash received from selling `shares` (eff_price*shares - commission)."""
    fill = fill_at(
        raw_price=raw_price,
        shares=shares,
        side="sell",
        market_cap_usd=market_cap_usd,
        canon=canon,
    )
    return fill.notional_usd - fill.commission_usd, fill


__all__ = [
    "FillResult",
    "Side",
    "apply_slippage",
    "buy_cash_required",
    "fill_at",
    "sell_cash_received",
    "tier_bps_midpoint",
]
