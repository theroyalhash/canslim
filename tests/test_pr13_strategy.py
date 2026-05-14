"""Entry/exit planners + portfolio bookkeeping."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest

from canslim._typing_helpers import to_date
from canslim.config import load_canon
from canslim.strategy.canon_view import CanonView
from canslim.strategy.portfolio import (
    Portfolio,
    Position,
    addon_size_shares,
    position_size_shares,
)
from canslim.strategy.strategy import (
    plan_entries,
    plan_exits,
    plan_regime_exit,
    update_position_tracking,
)


@pytest.fixture()
def canon() -> CanonView:
    return CanonView.from_dict(load_canon())


def _bars(
    symbol: str,
    n: int = 60,
    start_close: float = 100.0,
    slope: float = 0.001,
) -> pl.DataFrame:
    rows: list[dict[str, object]] = []
    d = date(2024, 1, 2)
    close = start_close
    while len(rows) < n:
        if d.weekday() < 5:
            rows.append(
                {
                    "bar_date": d,
                    "open": close,
                    "high": close * 1.01,
                    "low": close * 0.99,
                    "close": close,
                    "volume": 1_000_000,
                    "trade_count": 100,
                    "vwap": close,
                }
            )
            close *= 1 + slope
        d += timedelta(days=1)
    return pl.DataFrame(rows)


def test_position_size_shares_uses_initial_tranche(canon: CanonView) -> None:
    equity = 100_000.0
    price = 50.0
    shares = position_size_shares(
        equity_usd=equity,
        fill_price=price,
        position_size_pct=canon.sizing.position_size_pct,
        initial_tranche_pct=canon.pyramiding.initial_tranche_pct,
    )
    # 15% of $100k = $15k target, 50% tranche = $7,500 / $50 = 150 shares.
    assert shares == 150


def test_addon_size_shares_uses_addon_pct(canon: CanonView) -> None:
    shares = addon_size_shares(
        equity_usd=100_000.0,
        fill_price=50.0,
        position_size_pct=canon.sizing.position_size_pct,
        addon_pct=canon.pyramiding.add1_pct,
    )
    # 15% * 25% = 3.75% of equity / $50 = 75 shares.
    assert shares == 75


def test_plan_entries_respects_max_positions(canon: CanonView) -> None:
    pf = Portfolio(starting_cash=100_000.0, cash=100_000.0)
    eligible = [(f"S{i}", 100.0 - i) for i in range(20)]
    orders = plan_entries(
        portfolio=pf,
        eligible=eligible,
        bar_date=date(2024, 6, 3),
        equity_usd=100_000.0,
        canon=canon,
    )
    assert len(orders) == canon.sizing.max_open_positions


def test_plan_exits_hits_hard_stop_at_negative_7pct(canon: CanonView) -> None:
    pf = Portfolio(starting_cash=10_000.0, cash=0.0)
    pos = Position(
        symbol="AAA",
        entry_date=date(2024, 1, 2),
        pivot=100.0,
        shares=100,
        avg_entry_price=100.0,
        cost_basis_usd=10_000.0,
    )
    pos.last_close = 92.0  # -8% from entry
    pf.positions["AAA"] = pos
    bars = _bars("AAA", n=60)
    # Replace the last close with the drawdown level so plan_exits sees it.
    bars = bars.with_columns(
        pl.when(pl.col("bar_date") == bars["bar_date"].max())
        .then(92.0)
        .otherwise(pl.col("close"))
        .alias("close")
    )
    orders = plan_exits(
        portfolio=pf,
        bar_date=to_date(bars["bar_date"].max()),
        bars_by_symbol={"AAA": bars},
        canon=canon,
    )
    assert len(orders) == 1
    assert orders[0].reason == "e1.hard_stop"
    assert orders[0].shares_to_sell == 100


def test_update_position_tracking_bumps_high_water() -> None:
    pos = Position(
        symbol="AAA",
        entry_date=date(2024, 1, 2),
        pivot=100.0,
        shares=10,
        avg_entry_price=100.0,
        cost_basis_usd=1_000.0,
    )
    update_position_tracking(pos, 110.0)
    assert pos.high_water_pct == pytest.approx(0.10)
    update_position_tracking(pos, 105.0)
    # High-water doesn't drop back.
    assert pos.high_water_pct == pytest.approx(0.10)


def test_regime_exit_closes_all_in_three_sessions() -> None:
    pf = Portfolio(starting_cash=0.0, cash=0.0)
    pos = Position(
        symbol="AAA",
        entry_date=date(2024, 1, 2),
        pivot=100.0,
        shares=99,
        avg_entry_price=100.0,
        cost_basis_usd=9_900.0,
    )
    pf.positions["AAA"] = pos
    # Session 0: ~33 shares
    o0 = plan_regime_exit(portfolio=pf, bar_date=date(2024, 6, 3), session_index=0)
    # Session 1: ~33 shares
    o1 = plan_regime_exit(portfolio=pf, bar_date=date(2024, 6, 4), session_index=1)
    # Session 2: closes remainder
    o2 = plan_regime_exit(portfolio=pf, bar_date=date(2024, 6, 5), session_index=2)
    # The planner is stateless; in a real engine run pos.shares decreases
    # between sessions. Here we only verify the planner returns a non-zero
    # order each session and a full-close on the last one.
    assert o0[0].shares_to_sell > 0
    assert o1[0].shares_to_sell > 0
    assert o2[0].shares_to_sell == 99
