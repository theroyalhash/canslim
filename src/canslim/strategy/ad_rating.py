"""Accumulation / Distribution rating (Phase 3 implements)."""

from __future__ import annotations

from datetime import date


def ad_ratio(symbol: str, bar_date: date, window: int = 50) -> float | None:
    """A/D ratio = up_days_volume / down_days_volume over `window` days."""
    _ = (symbol, bar_date, window)
    raise NotImplementedError("Phase 3")
