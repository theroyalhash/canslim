"""Base pattern detectors (Phase 3 implements).

Five canonical patterns:
  - Cup-with-handle  (min 5 weeks, depth <= 33%, handle depth <= 12%)
  - Flat base        (5-7 weeks, depth <= 15%)
  - Double bottom    (8-12 weeks, second low >= first low - 5%)
  - VCP              (3+ volatility contractions)
  - Three-weeks-tight (< 2% weekly range x 3)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum


class PatternKind(StrEnum):
    """Recognized base patterns."""

    CUP_WITH_HANDLE = "cup_with_handle"
    FLAT_BASE = "flat_base"
    DOUBLE_BOTTOM = "double_bottom"
    VCP = "vcp"
    THREE_WEEKS_TIGHT = "three_weeks_tight"


@dataclass(frozen=True, slots=True)
class DetectedPattern:
    """A detected base with its pivot."""

    kind: PatternKind
    pivot: float
    base_start: date
    base_end: date


def detect_patterns(symbol: str, bar_date: date) -> list[DetectedPattern]:
    """Detect any valid bases as of `bar_date`. Empty list if none."""
    _ = (symbol, bar_date)
    return []
