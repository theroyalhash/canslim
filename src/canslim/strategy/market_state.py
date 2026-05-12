"""M — Market Direction state machine.

States:
  - clean_uptrend  (DD 0-3, SPY > 200SMA, no active correction)
  - under_pressure (DD 4-5)
  - downtrend      (DD >= 6 OR SPY < 200SMA buffer)
  - correction_with_ftd (downtrend ended by valid Follow-Through Day)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any


class MarketState(StrEnum):
    """Discrete M-gate state."""

    CLEAN_UPTREND = "clean_uptrend"
    UNDER_PRESSURE = "under_pressure"
    DOWNTREND = "downtrend"
    CORRECTION_WITH_FTD = "correction_with_ftd"


@dataclass(frozen=True, slots=True)
class MarketSnapshot:
    """Daily M-gate snapshot."""

    as_of: date
    state: MarketState
    spy_above_200sma: bool
    distribution_days: int
    ftd_active: bool
    allow_new_entries: bool


def evaluate_market_state(bar_date: date, canon: dict[str, Any]) -> MarketSnapshot:
    """Compute M-gate snapshot for `bar_date`. Phase 3 implementation."""
    _ = canon
    return MarketSnapshot(
        as_of=bar_date,
        state=MarketState.DOWNTREND,
        spy_above_200sma=False,
        distribution_days=0,
        ftd_active=False,
        allow_new_entries=False,
    )
