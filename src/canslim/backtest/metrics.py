"""Backtest performance metrics: Calmar, Sharpe, MaxDD, trade stats.

Inputs:
  - `equity_curve`: list of (bar_date, equity_usd) tuples, ordered.
  - `closed_trades`: list of `ClosedTrade` from `strategy.portfolio`.

All metrics are computed on the equity curve excluding the warmup
window (caller slices it before passing in).

Definitions:
  - `max_drawdown_pct`: most-negative trough relative to running peak.
  - `cagr`: compound annual growth rate using calendar-day span.
  - `calmar`: cagr / abs(max_drawdown_pct); +inf if MDD is exactly 0.
  - `sharpe`: mean(daily_return) / std(daily_return) * sqrt(252);
    risk-free rate is assumed 0 (PR13 simplification).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

from canslim.strategy.portfolio import ClosedTrade

TRADING_DAYS_PER_YEAR = 252
_MIN_BARS_FOR_SHARPE = 2


@dataclass(frozen=True, slots=True)
class BacktestMetrics:
    """Aggregate report payload for one window (IS or OOS)."""

    window_label: str
    start_date: date
    end_date: date
    starting_equity: float
    ending_equity: float
    cagr: float
    total_return_pct: float
    max_drawdown_pct: float
    sharpe: float
    calmar: float
    n_trades: int
    n_wins: int
    win_rate: float
    avg_trade_return_pct: float
    avg_winner_pct: float
    avg_loser_pct: float


def calmar(annualized_return: float, max_drawdown: float) -> float:
    """Calmar = ann_return / |max_dd|. +inf when max_dd == 0."""
    if max_drawdown == 0:
        return float("inf")
    return annualized_return / abs(max_drawdown)


def max_drawdown(equity_series: list[float]) -> float:
    """Max drawdown as a negative number (-0.15 = -15%). Zero if no draw."""
    if not equity_series:
        return 0.0
    peak = equity_series[0]
    worst = 0.0
    for e in equity_series:
        peak = max(peak, e)
        if peak > 0:
            dd = e / peak - 1.0
            worst = min(worst, dd)
    return worst


def cagr(starting_equity: float, ending_equity: float, n_calendar_days: int) -> float:
    """Compound annual growth rate over `n_calendar_days`."""
    if starting_equity <= 0 or n_calendar_days <= 0:
        return 0.0
    years = n_calendar_days / 365.25
    if years <= 0:
        return 0.0
    return float((ending_equity / starting_equity) ** (1.0 / years) - 1.0)


def sharpe(daily_returns: list[float]) -> float:
    """Sharpe = mean / std * sqrt(252). Zero std -> 0.0."""
    n = len(daily_returns)
    if n < _MIN_BARS_FOR_SHARPE:
        return 0.0
    mean = sum(daily_returns) / n
    var = sum((r - mean) ** 2 for r in daily_returns) / (n - 1)
    if var <= 0:
        return 0.0
    std = math.sqrt(var)
    if std == 0:
        return 0.0
    return mean / std * math.sqrt(TRADING_DAYS_PER_YEAR)


def daily_returns_from_equity(equity_series: list[float]) -> list[float]:
    """Compute log-style simple returns; skips the first bar."""
    out: list[float] = []
    for i in range(1, len(equity_series)):
        prev = equity_series[i - 1]
        cur = equity_series[i]
        if prev <= 0:
            continue
        out.append(cur / prev - 1.0)
    return out


def compute_metrics(
    *,
    window_label: str,
    equity_curve: list[tuple[date, float]],
    closed_trades: list[ClosedTrade],
) -> BacktestMetrics:
    """Compute all metrics for a window. Empty equity curve -> zeros."""
    if not equity_curve:
        return _zero_metrics(window_label)
    equities = [eq for _, eq in equity_curve]
    starting = equities[0]
    ending = equities[-1]
    start = equity_curve[0][0]
    end = equity_curve[-1][0]
    n_days = max((end - start).days, 1)

    mdd = max_drawdown(equities)
    ann_return = cagr(starting, ending, n_days)
    daily = daily_returns_from_equity(equities)
    sh = sharpe(daily)
    cal = calmar(ann_return, mdd)
    total_ret = ending / starting - 1.0 if starting > 0 else 0.0

    wins = [t for t in closed_trades if t.return_pct > 0]
    losses = [t for t in closed_trades if t.return_pct <= 0]
    n_trades = len(closed_trades)
    n_wins = len(wins)
    win_rate = n_wins / n_trades if n_trades > 0 else 0.0
    avg_return = sum(t.return_pct for t in closed_trades) / n_trades if n_trades > 0 else 0.0
    avg_winner = sum(t.return_pct for t in wins) / n_wins if n_wins > 0 else 0.0
    avg_loser = sum(t.return_pct for t in losses) / len(losses) if losses else 0.0

    return BacktestMetrics(
        window_label=window_label,
        start_date=start,
        end_date=end,
        starting_equity=starting,
        ending_equity=ending,
        cagr=ann_return,
        total_return_pct=total_ret,
        max_drawdown_pct=mdd,
        sharpe=sh,
        calmar=cal,
        n_trades=n_trades,
        n_wins=n_wins,
        win_rate=win_rate,
        avg_trade_return_pct=avg_return,
        avg_winner_pct=avg_winner,
        avg_loser_pct=avg_loser,
    )


def _zero_metrics(window_label: str) -> BacktestMetrics:
    today = date.today()
    return BacktestMetrics(
        window_label=window_label,
        start_date=today,
        end_date=today,
        starting_equity=0.0,
        ending_equity=0.0,
        cagr=0.0,
        total_return_pct=0.0,
        max_drawdown_pct=0.0,
        sharpe=0.0,
        calmar=0.0,
        n_trades=0,
        n_wins=0,
        win_rate=0.0,
        avg_trade_return_pct=0.0,
        avg_winner_pct=0.0,
        avg_loser_pct=0.0,
    )


__all__ = [
    "BacktestMetrics",
    "cagr",
    "calmar",
    "compute_metrics",
    "daily_returns_from_equity",
    "max_drawdown",
    "sharpe",
]
