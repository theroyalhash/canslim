"""Fill execution at the bar's open price.

Orders submitted on bar `t` close fill at bar `t+1` open. This module
takes the engine state + pending orders and applies cost-aware fills.
We never push slippage past the position's cash limit \u2014 if the order
would overdraw, we scale down to the maximum affordable share count.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from canslim._typing_helpers import to_float
from canslim.backtest.cost import buy_cash_required, sell_cash_received
from canslim.backtest.data_prep import SymbolBundle, latest_row_at
from canslim.strategy.canon_view import CanonView
from canslim.strategy.portfolio import ClosedTrade, Position
from canslim.strategy.strategy import AddOnOrder, EntryOrder, ExitOrder


@dataclass(slots=True)
class _MinimalState:
    """Structural protocol — what `_fill_pending` requires from EngineState."""

    portfolio: object
    pending_entries: list[EntryOrder]
    pending_addons: list[AddOnOrder]
    pending_exits: list[ExitOrder]


def fill_pending(
    *,
    bar_date: date,
    state: object,  # EngineState (avoid import cycle)
    bundles: dict[str, SymbolBundle],
    canon: CanonView,
) -> None:
    """Execute pending entries / add-ons / exits at today's open.

    Order of execution: exits first (frees cash), then add-ons, then new
    entries. This mirrors a live broker: when M flips off and we both
    sell and try to buy, the sells must clear first.
    """
    # ---- exits first to free cash for entries ----
    for order in state.pending_exits:  # type: ignore[attr-defined]
        bundle = bundles.get(order.symbol)
        if bundle is None or bar_date not in bundle.alive_dates:
            continue
        row = latest_row_at(bundle, bar_date)
        if row is None:
            continue
        _execute_exit(
            order=order,
            open_price=to_float(row["open"]),
            state=state,
            canon=canon,
            bar_date=bar_date,
        )
    state.pending_exits.clear()  # type: ignore[attr-defined]

    for order in state.pending_addons:  # type: ignore[attr-defined]
        bundle = bundles.get(order.symbol)
        if bundle is None or bar_date not in bundle.alive_dates:
            continue
        row = latest_row_at(bundle, bar_date)
        if row is None:
            continue
        _execute_addon(
            order=order,
            open_price=to_float(row["open"]),
            state=state,
            canon=canon,
            bar_date=bar_date,
        )
    state.pending_addons.clear()  # type: ignore[attr-defined]

    for order in state.pending_entries:  # type: ignore[attr-defined]
        bundle = bundles.get(order.symbol)
        if bundle is None or bar_date not in bundle.alive_dates:
            continue
        row = latest_row_at(bundle, bar_date)
        if row is None:
            continue
        _execute_entry(
            order=order,
            open_price=to_float(row["open"]),
            state=state,
            canon=canon,
            bar_date=bar_date,
        )
    state.pending_entries.clear()  # type: ignore[attr-defined]


def _execute_entry(
    *,
    order: EntryOrder,
    open_price: float,
    state: object,
    canon: CanonView,
    bar_date: date,
) -> None:
    portfolio = state.portfolio  # type: ignore[attr-defined]
    if open_price <= 0:
        return
    shares = order.target_shares
    needed, fill = buy_cash_required(
        raw_price=open_price, shares=shares, market_cap_usd=None, canon=canon
    )
    if needed > portfolio.cash:
        affordable = int(portfolio.cash // (open_price * 1.01))
        if affordable <= 0:
            return
        shares = affordable
        needed, fill = buy_cash_required(
            raw_price=open_price, shares=shares, market_cap_usd=None, canon=canon
        )
        if needed > portfolio.cash:
            return
    portfolio.cash -= needed
    pos = Position(
        symbol=order.symbol,
        entry_date=bar_date,
        pivot=order.pivot,
        shares=shares,
        avg_entry_price=fill.effective_price,
        cost_basis_usd=needed,
        last_close=fill.effective_price,
    )
    portfolio.positions[order.symbol] = pos


def _execute_addon(
    *,
    order: AddOnOrder,
    open_price: float,
    state: object,
    canon: CanonView,
    bar_date: date,
) -> None:
    portfolio = state.portfolio  # type: ignore[attr-defined]
    pos = portfolio.positions.get(order.symbol)
    if pos is None or open_price <= 0:
        return
    shares = order.target_shares
    needed, fill = buy_cash_required(
        raw_price=open_price, shares=shares, market_cap_usd=None, canon=canon
    )
    if needed > portfolio.cash:
        affordable = int(portfolio.cash // (open_price * 1.01))
        if affordable <= 0:
            return
        shares = affordable
        needed, fill = buy_cash_required(
            raw_price=open_price, shares=shares, market_cap_usd=None, canon=canon
        )
        if needed > portfolio.cash:
            return
    portfolio.cash -= needed
    total_shares = pos.shares + shares
    if total_shares > 0:
        pos.avg_entry_price = (
            (pos.avg_entry_price * pos.shares) + (fill.effective_price * shares)
        ) / total_shares
    pos.shares = total_shares
    pos.cost_basis_usd += needed
    pos.add_ons_taken += 1
    _ = bar_date


def _execute_exit(
    *,
    order: ExitOrder,
    open_price: float,
    state: object,
    canon: CanonView,
    bar_date: date,
) -> None:
    portfolio = state.portfolio  # type: ignore[attr-defined]
    pos = portfolio.positions.get(order.symbol)
    if pos is None or open_price <= 0:
        return
    shares = min(order.shares_to_sell, pos.shares)
    if shares <= 0:
        return
    proceeds, fill = sell_cash_received(
        raw_price=open_price, shares=shares, market_cap_usd=None, canon=canon
    )
    portfolio.cash += proceeds
    cost_basis_slice = pos.avg_entry_price * shares
    pnl = proceeds - cost_basis_slice
    return_pct = pnl / cost_basis_slice if cost_basis_slice > 0 else 0.0
    pos.shares -= shares
    pos.cost_basis_usd -= cost_basis_slice
    if order.reason.startswith("e3.partial"):
        pos.partial_profit_taken = True
    if pos.shares <= 0:
        portfolio.closed_trades.append(
            ClosedTrade(
                symbol=order.symbol,
                entry_date=pos.entry_date,
                exit_date=bar_date,
                entry_price=pos.avg_entry_price,
                exit_price=fill.effective_price,
                shares=shares,
                pnl_usd=pnl,
                return_pct=return_pct,
                exit_reason=order.reason,
                bars_held=pos.bars_held,
            )
        )
        if order.reason.startswith("e1.hard_stop"):
            cooldown = int(canon.exits.blacklist_cooldown_days * 7 / 5)
            portfolio.blacklist[order.symbol] = bar_date + timedelta(days=cooldown)
        portfolio.positions.pop(order.symbol, None)


__all__ = [
    "fill_pending",
]
