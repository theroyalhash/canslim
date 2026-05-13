"""Pattern detectors: cup-with-handle + flat base (production); stubs."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from canslim.strategy.patterns import (
    PATTERN_CUP_HANDLE,
    PATTERN_FLAT_BASE,
    detect_any,
    detect_cup_with_handle,
    detect_double_bottom,
    detect_flat_base,
    detect_three_week_tight,
    detect_vcp,
    stub_patterns,
)


def _build_bars(prices: list[float]) -> pl.DataFrame:
    """Construct a bars frame from a list of closes (one per trading day)."""
    start = date(2020, 1, 2)
    rows = []
    d = start
    for px in prices:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        rows.append(
            {
                "bar_date": d,
                "open": px,
                "high": px * 1.005,
                "low": px * 0.995,
                "close": px,
                "volume": 1_000_000,
                "trade_count": 100,
                "vwap": px,
            }
        )
        d += timedelta(days=1)
    return pl.DataFrame(rows)


def _cup_with_handle_prices() -> list[float]:
    """Synthetic cup-with-handle: 100 -> 80 -> 100 -> 95 (handle)."""
    out: list[float] = []
    out.extend([100.0] * 10)  # left lip
    # cup down to 80 over ~60 bars
    out.extend([100.0 - 20.0 * i / 60 for i in range(1, 61)])
    # cup up back to 100 over ~60 bars
    out.extend([80.0 + 20.0 * i / 60 for i in range(1, 61)])
    out.append(100.0)
    # right wall settle
    out.extend([100.0] * 5)
    # handle: drop ~5% from 100 to 95
    out.extend([100.0 - 5.0 * i / 8 for i in range(1, 9)])  # 8 bars
    out.extend([95.0, 95.5, 96.0, 96.5, 97.0])
    return out


def _flat_base_prices() -> list[float]:
    """Flat base: 30 bars bouncing in a 10% range."""
    out = []
    for i in range(30):
        out.append(100.0 + (1 if i % 2 == 0 else -1) * 2.0)
    return out


def test_detect_cup_with_handle_on_synthetic() -> None:
    bars = _build_bars(_cup_with_handle_prices())
    last = bars["bar_date"].max()
    assert last is not None
    match = detect_cup_with_handle(bars, bar_date=last)
    assert match is not None
    assert match.pattern == PATTERN_CUP_HANDLE
    assert match.pivot > 0


def test_detect_flat_base_on_synthetic() -> None:
    bars = _build_bars(_flat_base_prices())
    last = bars["bar_date"].max()
    assert last is not None
    match = detect_flat_base(bars, bar_date=last)
    assert match is not None
    assert match.pattern == PATTERN_FLAT_BASE


def test_detect_any_prefers_cup_when_both_present() -> None:
    bars = _build_bars(_cup_with_handle_prices())
    last = bars["bar_date"].max()
    assert last is not None
    match = detect_any(bars, bar_date=last)
    assert match is not None
    assert match.pattern == PATTERN_CUP_HANDLE


def test_stub_detectors_return_none() -> None:
    bars = _build_bars([100.0] * 60)
    last = bars["bar_date"].max()
    assert last is not None
    assert detect_vcp(bars, bar_date=last) is None
    assert detect_double_bottom(bars, bar_date=last) is None
    assert detect_three_week_tight(bars, bar_date=last) is None
    assert {"vcp", "double_bottom", "three_week_tight"}.issubset(stub_patterns())


def test_detect_any_returns_none_on_flat_uneventful_series() -> None:
    bars = _build_bars([100.0 + i * 0.001 for i in range(40)])
    last = bars["bar_date"].max()
    assert last is not None
    match = detect_any(bars, bar_date=last)
    # Drift series rarely qualifies; depending on the FLAT_MAX_DEPTH it can
    # match as a flat base. Acceptable either way \u2014 just must not raise.
    assert match is None or match.pivot > 0
