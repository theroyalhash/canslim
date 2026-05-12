"""Universe builder stub (Phase 2 implements).

CRITICAL (v1 lesson): MUST include `status=inactive` assets. Status=active-only
universe leaks survivorship bias and inflated v1 Calmar by ~0.4.
"""

from __future__ import annotations

from datetime import date


def build_universe(*, as_of: date) -> list[str]:
    """Return PIT universe symbols tradable as of `as_of`.

    Filters from canon.universe:
      - exchanges: NASDAQ/NYSE/ARCA
      - min_market_cap_usd, min_price_usd, dollar volume, shares
      - exclude ETF, REIT, SPAC
      - min_months_since_ipo (12)
      - survivorship-free: include delisted up to their delisting date
    """
    raise NotImplementedError("Phase 2")
