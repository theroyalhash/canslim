"""Backtest metrics: Calmar, Sharpe, MaxDD, compute_metrics."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from canslim.backtest.metrics import (
    cagr,
    calmar,
    compute_metrics,
    daily_returns_from_equity,
    max_drawdown,
    sharpe,
)
from canslim.strategy.portfolio import ClosedTrade


def test_calmar_basic() -> None:
    assert calmar(0.30, -0.15) == 2.0
    assert calmar(0.30, 0.0) == float("inf")


def test_max_drawdown_monotone_rise_is_zero() -> None:
    assert max_drawdown([1.0, 1.1, 1.2, 1.3]) == 0.0


def test_max_drawdown_basic() -> None:
    # Peak 100 -> trough 50 -> recovery
    series = [100.0, 110.0, 50.0, 60.0]
    assert max_drawdown(series) == (50.0 / 110.0 - 1.0)


def test_cagr_one_year_double_is_100pct() -> None:
    # 365.25 days, equity doubled -> CAGR ~ 1.0 (100%)
    assert cagr(100.0, 200.0, 365) == pytest.approx(1.0, abs=0.01)


def test_sharpe_zero_for_constant_series() -> None:
    assert sharpe([0.0, 0.0, 0.0, 0.0]) == 0.0


def test_daily_returns_skip_first_bar() -> None:
    rs = daily_returns_from_equity([100.0, 110.0, 105.0])
    assert len(rs) == 2
    assert rs[0] == pytest.approx(0.10, abs=1e-6)


def test_compute_metrics_aggregates_trades() -> None:
    start = date(2024, 1, 2)
    curve = [(start + timedelta(days=i), 100_000.0 + i * 100.0) for i in range(50)]
    trades = [
        ClosedTrade(
            symbol="AAA",
            entry_date=start,
            exit_date=start + timedelta(days=10),
            entry_price=100.0,
            exit_price=110.0,
            shares=100,
            pnl_usd=1000.0,
            return_pct=0.10,
            exit_reason="e3.partial",
            bars_held=10,
        ),
        ClosedTrade(
            symbol="BBB",
            entry_date=start,
            exit_date=start + timedelta(days=5),
            entry_price=100.0,
            exit_price=93.0,
            shares=100,
            pnl_usd=-700.0,
            return_pct=-0.07,
            exit_reason="e1.hard_stop",
            bars_held=5,
        ),
    ]
    m = compute_metrics(window_label="IS", equity_curve=curve, closed_trades=trades)
    assert m.n_trades == 2
    assert m.n_wins == 1
    assert m.win_rate == 0.5
    assert m.avg_winner_pct == 0.10
    assert m.avg_loser_pct == -0.07
