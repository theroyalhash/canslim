"""Backtest metrics: Calmar, Sharpe, MaxDD, etc. (Phase 3)."""

from __future__ import annotations


def calmar(annualized_return: float, max_drawdown: float) -> float:
    """Calmar = annualized return / |max drawdown|. Phase 3 wires properly."""
    if max_drawdown == 0:
        return float("inf")
    return annualized_return / abs(max_drawdown)
