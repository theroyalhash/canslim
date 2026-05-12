"""Breakout signal detection on top of detected patterns (Phase 3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, slots=True)
class BreakoutSignal:
    """A breakout signal for entry."""

    symbol: str
    bar_date: date
    pivot: float
    breakout_price: float
    breakout_volume: int


def detect_breakouts(symbols: list[str], bar_date: date) -> list[BreakoutSignal]:
    """Return symbols breaking out of valid bases on `bar_date`."""
    _ = (symbols, bar_date)
    return []
