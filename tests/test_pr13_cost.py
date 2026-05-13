"""Cost model: tier midpoints + slippage application + fill_at."""

from __future__ import annotations

import pytest

from canslim.backtest.cost import (
    apply_slippage,
    buy_cash_required,
    fill_at,
    sell_cash_received,
    tier_bps_midpoint,
)
from canslim.config import load_canon
from canslim.strategy.canon_view import CanonView


@pytest.fixture()
def canon() -> CanonView:
    return CanonView.from_dict(load_canon())


def test_tier_midpoint_picks_large_for_huge_mcap(canon: CanonView) -> None:
    bps = tier_bps_midpoint(100_000_000_000, canon)
    assert bps == (canon.costs.large_cap_min_bps + canon.costs.large_cap_max_bps) // 2


def test_tier_midpoint_picks_mid_for_10b(canon: CanonView) -> None:
    bps = tier_bps_midpoint(10_000_000_000, canon)
    assert bps == (canon.costs.mid_cap_min_bps + canon.costs.mid_cap_max_bps) // 2


def test_tier_midpoint_falls_back_to_small_on_none(canon: CanonView) -> None:
    bps = tier_bps_midpoint(None, canon)
    assert bps == (canon.costs.small_cap_min_bps + canon.costs.small_cap_max_bps) // 2


def test_apply_slippage_increases_buy_price() -> None:
    eff = apply_slippage(raw_price=100.0, side="buy", slippage_bps=10)
    assert eff > 100.0


def test_apply_slippage_decreases_sell_price() -> None:
    eff = apply_slippage(raw_price=100.0, side="sell", slippage_bps=10)
    assert eff < 100.0


def test_fill_at_buy_consumes_more_cash_than_raw(canon: CanonView) -> None:
    fill = fill_at(raw_price=100.0, shares=10, side="buy", market_cap_usd=None, canon=canon)
    assert fill.notional_usd > 100.0 * 10


def test_buy_cash_required_includes_commission(canon: CanonView) -> None:
    needed, fill = buy_cash_required(raw_price=100.0, shares=10, market_cap_usd=None, canon=canon)
    expected = fill.notional_usd + canon.costs.commission_per_share_usd * 10
    assert needed == pytest.approx(expected)


def test_sell_cash_received_subtracts_commission(canon: CanonView) -> None:
    proceeds, fill = sell_cash_received(
        raw_price=100.0, shares=10, market_cap_usd=None, canon=canon
    )
    expected = fill.notional_usd - canon.costs.commission_per_share_usd * 10
    assert proceeds == pytest.approx(expected)
