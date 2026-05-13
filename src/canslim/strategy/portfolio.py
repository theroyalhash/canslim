"""Portfolio state: open positions + book-keeping.

`Position` carries everything the exit hierarchy needs to make decisions
(entry date, weighted-average entry price, current size, pivot, hit-marks
for the partial-profit and time-stop rules). The engine owns a
`Portfolio` instance and mutates it on each fill.

Position sizing follows canon `sizing.position_size_pct` (15% per
position, 6 max). Pyramiding adds two tranches subject to canon
`pyramiding.*` rules; we record the weighted-average entry so the
hard-stop is computed against the blended cost basis.

Cash is tracked in dollars; equity = cash + sum(position.market_value).
The engine drives equity-mark-to-market each bar.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass(slots=True)
class Position:
    """An open long position with full add-on history."""

    symbol: str
    entry_date: date
    pivot: float  # original breakout pivot from the entry pattern
    shares: int  # current outstanding shares (post all adds and partials)
    avg_entry_price: float  # weighted-average across initial + add-ons
    cost_basis_usd: float  # total $ paid (sum of all fills, post slippage)
    add_ons_taken: int = 0  # number of pyramid adds completed (0..2)
    partial_profit_taken: bool = False  # e3 partial-profit fix executed?
    high_water_pct: float = 0.0  # max(close/avg_entry_price - 1) since entry
    bars_held: int = 0  # incremented each engine bar after entry
    last_close: float = 0.0  # most recent close (set by engine each bar)

    def market_value(self) -> float:
        """Mark-to-market at `last_close`."""
        return float(self.shares) * float(self.last_close)

    def unrealized_pnl_pct(self) -> float:
        """Unrealised P&L vs weighted-average entry."""
        if self.avg_entry_price <= 0:
            return 0.0
        return self.last_close / self.avg_entry_price - 1.0


@dataclass(slots=True)
class ClosedTrade:
    """A round-trip trade record used for reporting metrics."""

    symbol: str
    entry_date: date
    exit_date: date
    entry_price: float  # weighted average across the lifecycle
    exit_price: float  # weighted average across exit fills
    shares: int  # total shares traded
    pnl_usd: float  # net of commission + slippage on entry and exit
    return_pct: float  # pnl_usd / cost_basis_usd
    exit_reason: str  # e1..e8 code or "warmup"
    bars_held: int


@dataclass(slots=True)
class Portfolio:
    """Live engine state — cash + open positions + closed trades log."""

    starting_cash: float
    cash: float
    positions: dict[str, Position] = field(default_factory=dict)
    closed_trades: list[ClosedTrade] = field(default_factory=list)
    # M-gate-driven flag: when False the engine must not open new positions
    # and (per e6) close existing ones over three sessions.
    regime_open_for_entries: bool = True
    # Cooldown blacklist for hard-stopped symbols (canon e8).
    blacklist: dict[str, date] = field(default_factory=dict)

    def equity(self) -> float:
        """Cash + mark-to-market of open positions."""
        return self.cash + sum(p.market_value() for p in self.positions.values())

    def n_open(self) -> int:
        return len(self.positions)

    def can_open(self, max_positions: int) -> bool:
        return self.regime_open_for_entries and self.n_open() < max_positions

    def is_blacklisted(self, symbol: str, bar_date: date) -> bool:
        until = self.blacklist.get(symbol.upper())
        return until is not None and bar_date < until

    def remove_expired_blacklist(self, bar_date: date) -> None:
        expired = [k for k, d in self.blacklist.items() if bar_date >= d]
        for k in expired:
            self.blacklist.pop(k, None)


def position_size_shares(
    equity_usd: float,
    fill_price: float,
    *,
    position_size_pct: float,
    initial_tranche_pct: float,
) -> int:
    """Compute initial-tranche share count.

    The first fill takes `initial_tranche_pct` (50% canon) of the full
    target position size. Returns 0 when `fill_price` is non-positive or
    the size would be a fractional share.
    """
    if fill_price <= 0 or equity_usd <= 0:
        return 0
    target_usd = equity_usd * position_size_pct
    first_tranche_usd = target_usd * initial_tranche_pct
    shares = int(first_tranche_usd // fill_price)
    return max(0, shares)


def addon_size_shares(
    equity_usd: float,
    fill_price: float,
    *,
    position_size_pct: float,
    addon_pct: float,
) -> int:
    """Compute pyramid add-on share count.

    `addon_pct` is canon (0.25 for add1 and add2). Calculated against the
    same `position_size_pct * equity_usd` target as the initial tranche
    so the position never exceeds 100% of its target size.
    """
    if fill_price <= 0 or equity_usd <= 0:
        return 0
    target_usd = equity_usd * position_size_pct
    tranche_usd = target_usd * addon_pct
    shares = int(tranche_usd // fill_price)
    return max(0, shares)


__all__ = [
    "ClosedTrade",
    "Portfolio",
    "Position",
    "addon_size_shares",
    "position_size_shares",
]
