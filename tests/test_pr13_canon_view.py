"""CanonView projection from raw canon.yaml dict."""

from __future__ import annotations

from canslim.config import load_canon
from canslim.strategy.canon_view import CanonView


def test_canon_view_loads_all_sections() -> None:
    cv = CanonView.from_dict(load_canon())
    # spot-check a value from every section
    assert cv.c.min_eps_yoy_growth == 0.25
    assert cv.a.min_roe == 0.17
    assert cv.n.lookback_days_52w == 252
    assert cv.s.breakout_volume_multiplier == 1.40
    assert cv.l_.rs_entry_threshold == 85
    assert cv.i.ad_min_ratio == 1.25
    assert cv.m.spy_sma_period == 200
    assert cv.universe.min_price_usd == 10.0
    assert cv.sizing.position_size_pct == 0.15
    assert cv.pyramiding.initial_tranche_pct == 0.50
    assert cv.exits.hard_stop_pct == -0.07
    assert cv.costs.commission_per_share_usd == 0.0005


def test_canon_view_slippage_tiers_monotone() -> None:
    """Small-cap slippage should be >= mid-cap >= large-cap."""
    cv = CanonView.from_dict(load_canon())
    assert cv.costs.large_cap_max_bps <= cv.costs.mid_cap_min_bps
    assert cv.costs.mid_cap_max_bps <= cv.costs.small_cap_min_bps
