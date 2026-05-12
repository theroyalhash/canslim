"""CAN SLIM gates — C/A/S/L/I evaluators (M lives in market_state.py).

Phase 1: typed stubs returning False. All hard gates required for entry.
Each evaluator is pure: (symbol, bar_date, canon) -> bool.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any


@dataclass(frozen=True, slots=True)
class GateResult:
    """Result of a single gate evaluation.

    `passed`: bool — did the gate pass.
    `reason`: short machine-readable code, e.g. "c1.eps_yoy=0.18<0.25".
    `value`: optional numeric value at evaluation time (for audit).
    """

    name: str
    passed: bool
    reason: str
    value: float | None = None


def evaluate_c(symbol: str, bar_date: date, canon: dict[str, Any]) -> GateResult:
    """C — Current Quarterly EPS (c1: YoY >= 25%, c2: acceleration)."""
    _ = (symbol, bar_date, canon)
    return GateResult(name="C", passed=False, reason="stub", value=None)


def evaluate_a(symbol: str, bar_date: date, canon: dict[str, Any]) -> GateResult:
    """A — Annual Earnings + Quality (a1 CAGR, a2 TTM YoY, a3 ROE)."""
    _ = (symbol, bar_date, canon)
    return GateResult(name="A", passed=False, reason="stub", value=None)


def evaluate_s(symbol: str, bar_date: date, canon: dict[str, Any]) -> GateResult:
    """S — Supply/Demand (s1: breakout volume >= 1.40x 50d avg)."""
    _ = (symbol, bar_date, canon)
    return GateResult(name="S", passed=False, reason="stub", value=None)


def evaluate_l(symbol: str, bar_date: date, canon: dict[str, Any]) -> GateResult:
    """L — Leader vs Laggard (RS >= 85, RS line new high, GICS top-2 sector)."""
    _ = (symbol, bar_date, canon)
    return GateResult(name="L", passed=False, reason="stub", value=None)


def evaluate_i(symbol: str, bar_date: date, canon: dict[str, Any]) -> GateResult:
    """I — Institutional Sponsorship (i1: A/D ratio >= 1.25, rating B)."""
    _ = (symbol, bar_date, canon)
    return GateResult(name="I", passed=False, reason="stub", value=None)


def evaluate_all(
    symbol: str,
    bar_date: date,
    canon: dict[str, Any],
) -> tuple[bool, list[GateResult]]:
    """Run all per-symbol gates. Returns (all_passed, individual_results).

    The M gate lives in `market_state.py` and is checked separately at the
    portfolio level before per-symbol evaluation.
    """
    results = [
        evaluate_c(symbol, bar_date, canon),
        evaluate_a(symbol, bar_date, canon),
        evaluate_s(symbol, bar_date, canon),
        evaluate_l(symbol, bar_date, canon),
        evaluate_i(symbol, bar_date, canon),
    ]
    return all(r.passed for r in results), results
