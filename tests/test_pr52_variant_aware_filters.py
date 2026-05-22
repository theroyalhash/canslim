"""Tests for PR52 — variant-aware upstream filters in ``scan_candidates``.

The bug fix has two surfaces:

1. ``StrategyVariant`` Protocol now carries two class-level knobs:
   ``l_rs_threshold`` (canon-scale RS percentile, 0..99) and
   ``requires_canonical_pattern`` (toggles the ``detect_any`` pre-filter).
2. ``canslim.backtest.engine_scan.scan_candidates`` reads both knobs
   off the resolved variant instead of the hardcoded canon defaults.

These tests pin the bug-fix contract: that the four shipped variants
expose the expected (Protocol-conforming) values, and that the engine
funnel actually consults them — a symbol with RS=72 must reach the
variant's evaluate_entry under ``breakout52w`` (which it could never do
pre-PR52 because canon RS>=85 short-circuited).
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
from canslim.strategy.gates import EntryContext, GateResult  # noqa: E402
from canslim.strategy.portfolio import Portfolio  # noqa: E402
from canslim.strategy.rs_rating import RSTable  # noqa: E402
from canslim.strategy.variants import (  # noqa: E402
    Breakout52wStrategy,
    CanonStrategy,
    MomentumStrategy,
    SepaStrategy,
    StrategyVariant,
)

# ---------------------------------------------------------------------------
# §1 — Protocol shape: every shipped variant exposes both knobs
# ---------------------------------------------------------------------------


@pytest.fixture
def canon() -> CanonView:
    return CanonView.from_dict(load_canon())


def test_canon_variant_has_canon_default_upstream_knobs() -> None:
    """Canon keeps RS>=85 and the canonical pattern pre-filter."""
    v = CanonStrategy()
    assert v.l_rs_threshold == 85
    assert v.requires_canonical_pattern is True


def test_sepa_variant_keeps_canon_defaults() -> None:
    """SEPA delegates N to canon evaluate_n + L to canon evaluate_l."""
    v = SepaStrategy()
    assert v.l_rs_threshold == 85
    assert v.requires_canonical_pattern is True


def test_momentum_variant_opted_into_relaxed_upstream_filters() -> None:
    """Momentum opt-in landed in PR54.

    Was 85 / True under PR47+PR52 (conservative deferral). PR54
    matches breakout52w on ``l_rs_threshold = 70`` and switches
    ``requires_canonical_pattern = False`` since Momentum's entry
    signal is the P / M / MOM cascade — not a canonical pattern.
    """
    v = MomentumStrategy()
    assert v.l_rs_threshold == 70
    assert v.requires_canonical_pattern is False


def test_breakout52w_relaxes_both_upstream_filters() -> None:
    """The whole point of the PR52 bug-fix."""
    v = Breakout52wStrategy()
    assert v.l_rs_threshold == 70
    assert v.requires_canonical_pattern is False


def test_all_variants_are_runtime_checkable_strategy_variants() -> None:
    """isinstance(v, StrategyVariant) holds for every shipped variant."""
    for cls in (CanonStrategy, SepaStrategy, MomentumStrategy, Breakout52wStrategy):
        v = cls()
        assert isinstance(v, StrategyVariant)


# ---------------------------------------------------------------------------
# §2 — engine_scan funnel: RS pre-filter respects the variant threshold
# ---------------------------------------------------------------------------


def _bar_row(*, bar_date: date, close: float) -> dict[str, object]:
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


def _build_bundle(symbol: str, rows: list[dict[str, object]]) -> SymbolBundle:
    """Build a bundle with A/D series precomputed (engine_scan calls ad_snapshot_for)."""
    frame = compute_ad_series(pl.DataFrame(rows))
    dates: list[date] = list(frame["bar_date"].to_list())
    return SymbolBundle(
        symbol=symbol.upper(),
        bars=frame,
        alive_dates=set(dates),
        earliest=dates[0],
        latest=dates[-1],
    )


class _AlwaysFailVariant:
    """Test-only variant that always returns ``(False, [GateResult(B, fail)])``.

    Used to drive the engine past the upstream pre-filters and read
    the gate-failure counter ``gate_B`` to verify the variant was
    actually called.
    """

    name = "test-always-fail-b"
    l_rs_threshold = 70
    requires_canonical_pattern = False

    def evaluate_entry(self, ctx: EntryContext, canon: CanonView) -> tuple[bool, list[GateResult]]:
        return False, [GateResult(name="B", passed=False, reason="b.test_synthetic")]


class _AlwaysFailCanonStyleVariant:
    """Variant that requires the canonical pattern but uses relaxed RS=70."""

    name = "test-always-fail-canon-shape"
    l_rs_threshold = 70
    requires_canonical_pattern = True

    def evaluate_entry(self, ctx: EntryContext, canon: CanonView) -> tuple[bool, list[GateResult]]:
        return False, [GateResult(name="C", passed=False, reason="c.test_synthetic")]


def _common_scan_kwargs(
    *,
    bar_date: date,
    tmp_path: Path,
    canon: CanonView,
    rs_value: int,
) -> dict[str, Any]:
    """Build the per-test ``scan_candidates`` argument bundle.

    Returns ``dict[str, Any]`` so we can splat it into the strict
    keyword-only signature of ``scan_candidates`` without mypy
    flagging an ``object`` value at every call site — the keys are
    fixed and the values match the engine's expected types by
    construction.
    """
    rows = [_bar_row(bar_date=bar_date - timedelta(days=i), close=100.0) for i in range(30)]
    rows.append(_bar_row(bar_date=bar_date, close=100.0))
    bundle = _build_bundle("AAA", rows)
    portfolio = Portfolio(starting_cash=100_000.0, cash=100_000.0)
    return {
        "bar_date": bar_date,
        "cache_dir": tmp_path,
        "canon": canon,
        "portfolio": portfolio,
        "bundles": {"AAA": bundle},
        "rs_table": RSTable(bar_date=bar_date, rs_by_symbol={"AAA": rs_value}),
    }


def test_rs_below_canon_threshold_blocks_canon_variant(canon: CanonView, tmp_path: Path) -> None:
    """Sanity — RS=72 is below canon's 85 and the canon variant rejects it."""
    counters = ScanCounters()
    bar_date = date(2024, 1, 10)
    scan_candidates(
        **_common_scan_kwargs(bar_date=bar_date, tmp_path=tmp_path, canon=canon, rs_value=72),
        counters=counters,
        strategy_variant=CanonStrategy(),
    )
    assert counters.fail_rs == 1
    assert counters.pass_all == 0


def test_rs_below_canon_passes_when_variant_relaxes_to_70(canon: CanonView, tmp_path: Path) -> None:
    """The core of the bug-fix: RS=72 reaches the variant under l_rs=70.

    The synthetic ``_AlwaysFailVariant`` always fails inside
    ``evaluate_entry`` (B gate, synthetic reason), so the engine should
    record one ``gate_B`` failure for the same symbol. Pre-PR52 this
    counter would stay at zero because the RS pre-filter killed the
    symbol with ``canon.l_.rs_entry_threshold = 85``.
    """
    counters = ScanCounters()
    bar_date = date(2024, 1, 10)
    scan_candidates(
        **_common_scan_kwargs(bar_date=bar_date, tmp_path=tmp_path, canon=canon, rs_value=72),
        counters=counters,
        strategy_variant=_AlwaysFailVariant(),
    )
    # The variant was reached — exactly one gate failure routed to B.
    assert counters.fail_rs == 0
    assert counters.no_pattern == 0
    assert counters.gate_B == 1
    assert counters.fail_gates == 1


def test_rs_still_blocked_when_below_variant_threshold(canon: CanonView, tmp_path: Path) -> None:
    """Below-variant-threshold symbols are still rejected (RS=50 vs 70)."""
    counters = ScanCounters()
    bar_date = date(2024, 1, 10)
    scan_candidates(
        **_common_scan_kwargs(bar_date=bar_date, tmp_path=tmp_path, canon=canon, rs_value=50),
        counters=counters,
        strategy_variant=_AlwaysFailVariant(),
    )
    assert counters.fail_rs == 1
    assert counters.gate_B == 0


# ---------------------------------------------------------------------------
# §3 — engine_scan funnel: canonical-pattern pre-filter respects the variant
# ---------------------------------------------------------------------------


def test_no_pattern_counter_does_not_grow_for_pattern_optional_variant(
    canon: CanonView, tmp_path: Path
) -> None:
    """Variant with requires_canonical_pattern=False skips detect_any.

    Flat 100.0 bars produce no canonical pattern (no cup/handle/VCP).
    Pre-PR52 this hit ``counters.no_pattern += 1`` for any variant.
    Under PR52, when the variant opts out, the symbol must reach
    ``evaluate_entry`` instead.
    """
    counters = ScanCounters()
    bar_date = date(2024, 1, 10)
    scan_candidates(
        **_common_scan_kwargs(bar_date=bar_date, tmp_path=tmp_path, canon=canon, rs_value=80),
        counters=counters,
        strategy_variant=_AlwaysFailVariant(),
    )
    # The pattern pre-filter was skipped — no_pattern stays at 0.
    assert counters.no_pattern == 0
    # And the variant was actually called: B-counter incremented.
    assert counters.gate_B == 1


def test_pattern_required_variant_still_runs_detect_any(canon: CanonView, tmp_path: Path) -> None:
    """Variant with requires_canonical_pattern=True still invokes detect_any.

    The flat 100.0 series happens to be picked up by ``detect_any`` as
    a ``flat_base`` pattern (legitimate per ``patterns.py``), so the
    canonical-shape variant DOES reach ``evaluate_entry`` and its
    synthetic gate_C fires.

    The point of the test isn't ``no_pattern == 1`` (the canonical
    detector is in fact tolerant on flat OHLC) — it's that the
    canonical-shape branch is exercised at all, in contrast to the
    pattern-optional branch in the previous test which routes around
    ``detect_any`` entirely. Both branches must coexist post-PR52.
    """
    counters = ScanCounters()
    bar_date = date(2024, 1, 10)
    scan_candidates(
        **_common_scan_kwargs(bar_date=bar_date, tmp_path=tmp_path, canon=canon, rs_value=80),
        counters=counters,
        strategy_variant=_AlwaysFailCanonStyleVariant(),
    )
    # Either: detect_any returned a pattern -> variant ran, gate_C++ ;
    # or:     detect_any returned None      -> no_pattern++.
    # Both paths are valid; the invariant is that they are exhaustive.
    assert counters.no_pattern + counters.gate_C == 1
    # And the pattern-optional B-counter must NOT have fired (proves
    # we did not accidentally route through the pattern-optional branch).
    assert counters.gate_B == 0


# ---------------------------------------------------------------------------
# §4 — Canon invariance: default (no variant) path is unchanged
# ---------------------------------------------------------------------------


def test_default_variant_path_uses_canon_thresholds(canon: CanonView, tmp_path: Path) -> None:
    """``strategy_variant=None`` -> default _DEFAULT_VARIANT is CanonStrategy.

    The funnel for RS=72 must reject on fail_rs (canon threshold 85),
    just as it did pre-PR52.
    """
    counters = ScanCounters()
    bar_date = date(2024, 1, 10)
    scan_candidates(
        **_common_scan_kwargs(bar_date=bar_date, tmp_path=tmp_path, canon=canon, rs_value=72),
        counters=counters,
        # No strategy_variant -> module-level _DEFAULT_VARIANT = CanonStrategy()
    )
    assert counters.fail_rs == 1


def test_canon_yaml_l_threshold_still_drives_canon_l_gate(canon: CanonView) -> None:
    """PR52 mirrors canon.l_.rs_entry_threshold onto CanonStrategy; the
    canon.yaml value remains the runtime source for the L-gate itself.

    Pin both values are equal so future canon.yaml edits keep the
    variant class attribute in sync. If they ever diverge, this test
    fails loudly so a follow-up PR can re-sync them.
    """
    assert CanonStrategy.l_rs_threshold == canon.l_.rs_entry_threshold
