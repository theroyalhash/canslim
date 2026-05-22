"""Regression tests for PR54 \u2014 Momentum opt-in to relaxed upstream filters.

PR47 shipped Momentum with implicit canon defaults (RS>=85, canonical
pattern required). PR52 surfaced the bug for breakout52w and opted
that variant into 70 / False, but left Momentum on the conservative
defaults so the PR47 acceptance baseline would not silently shift.
PR54 flips Momentum to the same upstream knobs as breakout52w so its
own ``evaluate_entry`` actually runs on the relaxed cohort.

These tests pin the change at two layers:

1. The class attribute values themselves (the contract surface).
2. The engine_scan funnel \u2014 a symbol with RS=72 must reach
   ``MomentumStrategy.evaluate_entry`` under PR54; the same symbol
   must still be rejected upstream under ``CanonStrategy``.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from canslim.backtest.data_prep import SymbolBundle  # noqa: E402
from canslim.backtest.engine_scan import scan_candidates  # noqa: E402
from canslim.backtest.scan_counters import ScanCounters  # noqa: E402
from canslim.config import load_canon  # noqa: E402
from canslim.strategy.ad_rating import compute_ad_series  # noqa: E402
from canslim.strategy.canon_view import CanonView  # noqa: E402
from canslim.strategy.portfolio import Portfolio  # noqa: E402
from canslim.strategy.rs_rating import RSTable  # noqa: E402
from canslim.strategy.variants import CanonStrategy, MomentumStrategy  # noqa: E402

# ---------------------------------------------------------------------------
# Fixtures + helpers (kept local on purpose \u2014 PR52's test file owns the
# shared funnel helpers, but duplicating two tiny builders here keeps
# this test file self-contained so it can be deleted in isolation if
# the PR54 opt-in is ever re-evaluated.)
# ---------------------------------------------------------------------------


@pytest.fixture
def canon() -> CanonView:
    return CanonView.from_dict(load_canon())


def _bar_row(*, bar_date: date, close: float = 100.0) -> dict[str, object]:
    return {
        "bar_date": bar_date,
        "open": close,
        "high": close * 1.01,
        "low": close * 0.99,
        "close": close,
        "volume": 1_000_000,
        "trade_count": 5_000,
        "vwap": close,
        "dollar_volume": close * 1_000_000,
        "dollar_volume_50d": 1e9,
        "avg_shares_50d": 1e7,
    }


def _bundle(symbol: str, end: date, n: int = 31) -> SymbolBundle:
    rows = [_bar_row(bar_date=end - timedelta(days=n - 1 - i)) for i in range(n)]
    frame = compute_ad_series(pl.DataFrame(rows))
    dates = list(frame["bar_date"].to_list())
    return SymbolBundle(
        symbol=symbol.upper(),
        bars=frame,
        alive_dates=set(dates),
        earliest=dates[0],
        latest=dates[-1],
    )


def _scan_kwargs(
    *,
    bar_date: date,
    tmp_path: Path,
    canon: CanonView,
    rs_value: int,
) -> dict[str, Any]:
    return {
        "bar_date": bar_date,
        "cache_dir": tmp_path,
        "canon": canon,
        "portfolio": Portfolio(starting_cash=100_000.0, cash=100_000.0),
        "bundles": {"AAA": _bundle("AAA", bar_date)},
        "rs_table": RSTable(bar_date=bar_date, rs_by_symbol={"AAA": rs_value}),
    }


# ---------------------------------------------------------------------------
# 1) Contract surface \u2014 class attributes
# ---------------------------------------------------------------------------


def test_momentum_l_rs_threshold_is_70() -> None:
    """Was 85 under PR47+PR52. PR54 lowers to match breakout52w."""
    assert MomentumStrategy.l_rs_threshold == 70


def test_momentum_requires_canonical_pattern_is_false() -> None:
    """Was True under PR47+PR52 (conservative). PR54 reflects real design."""
    assert MomentumStrategy.requires_canonical_pattern is False


def test_momentum_l_rs_threshold_matches_breakout52w() -> None:
    """Apples-to-apples comparison rationale — acceptance run parity."""
    from canslim.strategy.variants import Breakout52wStrategy

    assert MomentumStrategy.l_rs_threshold == Breakout52wStrategy.l_rs_threshold


# ---------------------------------------------------------------------------
# 2) Engine funnel \u2014 RS=72 reaches MomentumStrategy.evaluate_entry
# ---------------------------------------------------------------------------


def test_momentum_variant_reaches_evaluate_entry_at_rs_72(canon: CanonView, tmp_path: Path) -> None:
    """Under PR54, RS=72 is above Momentum's ``l_rs_threshold = 70``.

    Momentum's ``evaluate_entry`` will then run \u2014 and immediately fail
    on ``p.no_features`` since the synthetic ``tmp_path`` has no
    precomputed features parquet for AAA. The exact internal fail is
    not what we are pinning; what we ARE pinning is that the upstream
    pre-filters let the symbol through to the variant rather than
    short-circuiting on ``fail_rs`` / ``no_pattern``.
    """
    counters = ScanCounters()
    scan_candidates(
        **_scan_kwargs(
            bar_date=date(2024, 1, 10),
            tmp_path=tmp_path,
            canon=canon,
            rs_value=72,
        ),
        counters=counters,
        strategy_variant=MomentumStrategy(),
    )
    # Upstream filters did NOT eat the symbol.
    assert counters.fail_rs == 0
    assert counters.no_pattern == 0
    # And the variant was actually called \u2014 ``evaluate_entry`` failed
    # internally so ``fail_gates`` registered the rejection. The P
    # gate maps to ``gate_P`` (see PR47's MOMENTUM_LETTERS mapping).
    assert counters.fail_gates == 1
    assert counters.gate_P == 1


def test_momentum_variant_still_blocked_at_rs_50(canon: CanonView, tmp_path: Path) -> None:
    """RS=50 is below the relaxed 70 floor \u2014 still rejected upstream."""
    counters = ScanCounters()
    scan_candidates(
        **_scan_kwargs(
            bar_date=date(2024, 1, 10),
            tmp_path=tmp_path,
            canon=canon,
            rs_value=50,
        ),
        counters=counters,
        strategy_variant=MomentumStrategy(),
    )
    assert counters.fail_rs == 1
    assert counters.gate_P == 0


def test_canon_variant_still_rejects_rs_72_unchanged(canon: CanonView, tmp_path: Path) -> None:
    """Inverse pin \u2014 CanonStrategy keeps its 85 floor; RS=72 is rejected.

    This is the PR54 invariance guarantee: only Momentum's two knobs
    move. Canon's behaviour is byte-identical to pre-PR54 main.
    """
    counters = ScanCounters()
    scan_candidates(
        **_scan_kwargs(
            bar_date=date(2024, 1, 10),
            tmp_path=tmp_path,
            canon=canon,
            rs_value=72,
        ),
        counters=counters,
        strategy_variant=CanonStrategy(),
    )
    assert counters.fail_rs == 1
    assert counters.pass_all == 0


# ---------------------------------------------------------------------------
# 3) Pattern-optional path \u2014 detect_any is skipped for Momentum
# ---------------------------------------------------------------------------


def test_momentum_skips_canonical_pattern_pre_filter(canon: CanonView, tmp_path: Path) -> None:
    """Even on bars with no canonical pattern, Momentum still reaches
    ``evaluate_entry`` because ``requires_canonical_pattern = False``.

    The bundle in ``_scan_kwargs`` ships 31 flat-price bars; under
    canon defaults this either yields a tolerant ``flat_base`` (still
    a pattern, so the pre-filter does not reject) or no pattern at
    all. Pre-PR54 Momentum would have followed the canon-default
    branch; post-PR54 it must skip ``detect_any`` entirely.
    """
    counters = ScanCounters()
    scan_candidates(
        **_scan_kwargs(
            bar_date=date(2024, 1, 10),
            tmp_path=tmp_path,
            canon=canon,
            rs_value=80,
        ),
        counters=counters,
        strategy_variant=MomentumStrategy(),
    )
    # The variant ran; ``no_pattern`` must NOT have been incremented
    # by detect_any (regardless of whether ``flat_base`` would have
    # matched here \u2014 the branch is unreachable for Momentum now).
    assert counters.no_pattern == 0
    # And the variant's P gate fired its synthetic no_features fail.
    assert counters.gate_P == 1
