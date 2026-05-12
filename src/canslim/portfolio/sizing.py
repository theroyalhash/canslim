"""Position sizing: 15% per position, max 6 (canon)."""

from __future__ import annotations


def position_size_usd(locked_capital: float, position_size_pct: float = 0.15) -> float:
    """Phase 1 helper used in smoke test. Phase 4 wires capital governance."""
    if locked_capital <= 0:
        raise ValueError("locked_capital must be positive")
    if not (0.0 < position_size_pct <= 1.0):
        raise ValueError("position_size_pct must be in (0, 1]")
    return locked_capital * position_size_pct
