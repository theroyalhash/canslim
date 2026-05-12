"""Event-driven backtest engine (Phase 3 implements, prefer single file)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    """Backtest configuration."""

    start: date
    end: date
    starting_equity: float
    canon_path: str


@dataclass(frozen=True, slots=True)
class BacktestResult:
    """Top-level backtest result."""

    calmar: float
    sharpe: float
    max_drawdown: float
    n_trades: int


def run_backtest(config: BacktestConfig) -> BacktestResult:
    """Run a single-pass event-driven backtest."""
    _ = config
    raise NotImplementedError("Phase 3")
