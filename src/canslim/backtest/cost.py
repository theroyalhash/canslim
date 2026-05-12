"""Per-stock slippage + commission cost model (Phase 3)."""

from __future__ import annotations


def estimate_slippage_bps(market_cap_usd: float) -> int:
    """Conservative midpoint slippage by market cap bucket.

    Large-cap (>$50B): 2-5 bps -> 3
    Mid-cap ($5B-$50B): 5-15 bps -> 10
    Small-cap ($300M-$5B): 15-40 bps -> 25
    """
    _ = market_cap_usd
    raise NotImplementedError("Phase 3")
