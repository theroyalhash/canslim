"""Entry composer + exit hierarchy orchestrator (Phase 3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, slots=True)
class EntryDecision:
    """Composed entry decision after all gates + signal."""

    symbol: str
    bar_date: date
    pivot: float
    initial_tranche_pct: float


@dataclass(frozen=True, slots=True)
class ExitDecision:
    """Composed exit decision from the 8-priority hierarchy."""

    symbol: str
    bar_date: date
    reason: str  # hard_stop | trail | partial | climax | time | regime | earnings
    fraction: float  # 1.0 full close, 0.5 partial


def compose_entries(bar_date: date) -> list[EntryDecision]:
    """Return all entry decisions for `bar_date`."""
    _ = bar_date
    return []


def compose_exits(bar_date: date) -> list[ExitDecision]:
    """Return all exit decisions for `bar_date` per 8-priority hierarchy."""
    _ = bar_date
    return []
