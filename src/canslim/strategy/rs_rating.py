"""IBD-style Relative Strength rating (Phase 3 implements).

Formula:
  weighted_return = 2*R(3m) + 1*R(6m) + 1*R(9m) + 1*R(12m)
  Compute across full universe -> percentile rank -> * 99 + 1 (scale 1..99)
"""

from __future__ import annotations

from datetime import date


def compute_rs_ratings(symbols: list[str], bar_date: date) -> dict[str, int]:
    """Return symbol -> RS rating (1..99) as of `bar_date`."""
    _ = (symbols, bar_date)
    raise NotImplementedError("Phase 3")
