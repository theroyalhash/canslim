"""Risk engine pre-trade checks (Phase 4 wires; Phase 3 calls it from backtest)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RiskCheckResult:
    """Pre-trade risk check outcome."""

    allowed: bool
    reason: str


def check_entry(symbol: str, *, open_positions: int, max_concurrent: int = 6) -> RiskCheckResult:
    """Phase 1 stub. Real implementation: leverage, concurrent, regime, daily loss."""
    if open_positions >= max_concurrent:
        return RiskCheckResult(allowed=False, reason=f"max_concurrent={max_concurrent}")
    return RiskCheckResult(allowed=False, reason=f"stub:gates_not_implemented:{symbol}")
