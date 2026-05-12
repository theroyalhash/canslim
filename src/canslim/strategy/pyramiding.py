"""50/25/25 pyramiding add-on logic (Phase 3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, slots=True)
class AddOnDecision:
    """A pyramid add-on order decision."""

    symbol: str
    bar_date: date
    pivot: float
    tranche_pct: float  # 0.25 typical
    trigger_above_pivot: float  # 0.025 or 0.050


def plan_addons(symbol: str, entry_date: date, pivot: float) -> list[AddOnDecision]:
    """Plan up to two pyramid add-ons subject to canon.pyramiding rules."""
    _ = (symbol, entry_date, pivot)
    return []
