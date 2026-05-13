"""Chart pattern detectors used by the N-gate.

PR13 ships two production patterns and three stubs:

  Production
    * cup-with-handle  — O'Neill canon
    * flat base        — O'Neill canon

  Stubs (warning-logged, return None and never fire entries)
    * VCP              — volatility contraction pattern
    * double bottom
    * 3-week tight

The detectors operate over a single symbol's OHLCV history at a given
`bar_date`. They are intentionally pure functions: pass in the bars
sliced to bar_date and they return a `PatternMatch | None`. This makes
them trivially unit-testable with synthetic price series.

Pivot definition (O'Neill): the breakout trigger is the highest close
in the pattern's right wall (cup handle high, or flat base high) plus
$0.10. The engine fires an N-gate breakout when `close >= pivot AND
volume >= 1.4 * volume_50d_avg` (S-gate).

NOT changing this detector roster without a canon-change/... PR.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

import polars as pl

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Canon constants
# ---------------------------------------------------------------------------

PIVOT_OFFSET = 0.10  # $0.10 above the pattern's right-wall high

# Cup-with-handle (canon n_gate.patterns.cup_with_handle.*)
# canon `min_weeks=5` is the cup itself; we add ~1 week minimum handle.
# A trading week ~= 5 trading days.
CUP_MIN_BARS = 25  # canon min_weeks=5 → 5 weeks * 5 days
CUP_MAX_BARS = 325  # ~65 weeks upper bound (O'Neill canon)
CUP_MIN_DEPTH = 0.12  # PR13 helper floor; canon only specifies max_depth
CUP_MAX_DEPTH = 0.33  # canon n_gate.patterns.cup_with_handle.max_depth
HANDLE_MIN_BARS = 5  # ~1 week
HANDLE_MAX_BARS = 20  # cap at 4 weeks
HANDLE_MAX_DEPTH = 0.12  # canon n_gate.patterns.cup_with_handle.max_handle_depth
HANDLE_UPPER_HALF_FRACTION = 0.50  # handle must sit in upper half of cup

# Flat base (canon n_gate.patterns.flat_base.*)
FLAT_MIN_BARS = 25  # canon min_weeks=5
FLAT_MAX_BARS = 35  # canon max_weeks=7 → 7*5
FLAT_MAX_DEPTH = 0.15  # canon max_depth

PATTERN_CUP_HANDLE = "cup_with_handle"
PATTERN_FLAT_BASE = "flat_base"
PATTERN_VCP = "vcp"
PATTERN_DOUBLE_BOTTOM = "double_bottom"
PATTERN_THREE_WEEK_TIGHT = "three_week_tight"

_STUB_PATTERNS: frozenset[str] = frozenset(
    {PATTERN_VCP, PATTERN_DOUBLE_BOTTOM, PATTERN_THREE_WEEK_TIGHT}
)


@dataclass(frozen=True, slots=True)
class PatternMatch:
    """A detected pattern with its breakout pivot and depth diagnostics."""

    pattern: str
    bar_date: date
    pivot: float
    depth: float  # drawdown from left lip / base top to bottom
    left_lip: float  # left wall high
    bottom: float
    right_wall: float  # handle high (cup) or base high (flat)
    length_bars: int


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _eligible_bars(bars: pl.DataFrame, bar_date: date) -> pl.DataFrame:
    """Slice `bars` to rows with bar_date <= the requested date, sorted asc."""
    if bars.is_empty():
        return bars
    return bars.filter(pl.col("bar_date") <= bar_date).sort("bar_date")


def _high_series(bars: pl.DataFrame) -> list[float]:
    return [float(x) for x in bars["high"].to_list()]


def _low_series(bars: pl.DataFrame) -> list[float]:
    return [float(x) for x in bars["low"].to_list()]


# ---------------------------------------------------------------------------
# Cup-with-handle
# ---------------------------------------------------------------------------


def detect_cup_with_handle(  # noqa: PLR0912
    bars: pl.DataFrame,
    *,
    bar_date: date,
) -> PatternMatch | None:
    """Detect a cup-with-handle ending at `bar_date`.

    Canon checks (O'Neill):
      1. Cup length in [35, 325] trading days.
      2. Cup depth (left_lip - bottom) / left_lip in [0.12, 0.33].
      3. Handle length in [5, 20] trading days.
      4. Handle depth <= 0.50 x cup depth.
      5. Handle high sits in the upper half of the cup
         (handle_high >= left_lip - 0.5 x cup_depth_dollar).
      6. Pivot = handle_high + 0.10.

    Search strategy: take the last `HANDLE_MAX_BARS` bars as the candidate
    handle, then look back across [CUP_MIN_BARS, CUP_MAX_BARS] for the
    left lip and bottom. Returns the deepest valid configuration; None
    when no configuration passes all checks.
    """
    eligible = _eligible_bars(bars, bar_date)
    if eligible.height < CUP_MIN_BARS + HANDLE_MIN_BARS:
        return None

    highs = _high_series(eligible)
    lows = _low_series(eligible)
    n = len(highs)

    # Fast-fail: cheapest possible cup is the last (CUP_MIN_BARS+HANDLE_MIN_BARS)
    # bars. If its drawdown is already < CUP_MIN_DEPTH there is no chance any
    # longer window will satisfy the depth gate either (depth is monotone in
    # widening the window only when the new bars extend the bottom — but the
    # right wall is fixed, so we use the widest window for the floor check).
    widest_window = min(CUP_MAX_BARS + HANDLE_MAX_BARS, n)
    floor_slice_high = max(highs[-widest_window:])
    floor_slice_low = min(lows[-widest_window:])
    if floor_slice_high <= 0:
        return None
    max_possible_depth = (floor_slice_high - floor_slice_low) / floor_slice_high
    if max_possible_depth < CUP_MIN_DEPTH:
        return None

    best: PatternMatch | None = None
    # Try handle lengths from HANDLE_MIN_BARS..HANDLE_MAX_BARS bars ending at n-1.
    for handle_len in range(HANDLE_MIN_BARS, HANDLE_MAX_BARS + 1):
        if handle_len >= n:
            break
        handle_start = n - handle_len
        handle_high = max(highs[handle_start:])
        handle_low = min(lows[handle_start:])
        # Try cup lengths from CUP_MIN_BARS..min(CUP_MAX_BARS, available).
        max_cup_end = handle_start  # cup ends where handle begins
        for cup_len in range(CUP_MIN_BARS, CUP_MAX_BARS + 1):
            cup_start = max_cup_end - cup_len
            if cup_start < 0:
                break
            left_lip = highs[cup_start]
            cup_slice_lows = lows[cup_start:max_cup_end]
            cup_slice_highs = highs[cup_start:max_cup_end]
            bottom = min(cup_slice_lows)
            right_lip = max(cup_slice_highs)
            if left_lip <= 0 or bottom <= 0:
                continue
            cup_depth_pct = (left_lip - bottom) / left_lip
            if not (CUP_MIN_DEPTH <= cup_depth_pct <= CUP_MAX_DEPTH):
                continue
            # Right lip should approach left lip (within 10%).
            if right_lip < left_lip * 0.90:
                continue
            # Handle must sit in upper half of cup (no more than half-way down).
            cup_depth_dollar = left_lip - bottom
            handle_floor = left_lip - HANDLE_UPPER_HALF_FRACTION * cup_depth_dollar
            if handle_low < handle_floor:
                continue
            # Handle depth (drawdown %) ≤ canon max_handle_depth (0.12).
            if handle_high <= 0:
                continue
            handle_depth_pct = (handle_high - handle_low) / handle_high
            if handle_depth_pct > HANDLE_MAX_DEPTH:
                continue
            match = PatternMatch(
                pattern=PATTERN_CUP_HANDLE,
                bar_date=bar_date,
                pivot=handle_high + PIVOT_OFFSET,
                depth=cup_depth_pct,
                left_lip=left_lip,
                bottom=bottom,
                right_wall=handle_high,
                length_bars=cup_len + handle_len,
            )
            if best is None or match.depth > best.depth:
                best = match
    return best


# ---------------------------------------------------------------------------
# Flat base
# ---------------------------------------------------------------------------


def detect_flat_base(
    bars: pl.DataFrame,
    *,
    bar_date: date,
) -> PatternMatch | None:
    """Detect a flat base ending at `bar_date`.

    Canon checks (n_gate.patterns.flat_base.*):
      1. Base length in [FLAT_MIN_BARS, FLAT_MAX_BARS] trading days
         (canon min_weeks=5 -> 25 bars; canon max_weeks=7 -> 35 bars).
      2. Drawdown (high - low) / high <= FLAT_MAX_DEPTH (canon 0.15)
         across the base.
      3. Pivot = base_high + PIVOT_OFFSET ($0.10).
    """
    eligible = _eligible_bars(bars, bar_date)
    if eligible.height < FLAT_MIN_BARS:
        return None
    highs = _high_series(eligible)
    lows = _low_series(eligible)
    n = len(highs)

    best: PatternMatch | None = None
    for base_len in range(FLAT_MIN_BARS, FLAT_MAX_BARS + 1):
        if base_len > n:
            break
        start = n - base_len
        base_high = max(highs[start:])
        base_low = min(lows[start:])
        if base_high <= 0:
            continue
        depth = (base_high - base_low) / base_high
        if depth > FLAT_MAX_DEPTH:
            continue
        match = PatternMatch(
            pattern=PATTERN_FLAT_BASE,
            bar_date=bar_date,
            pivot=base_high + PIVOT_OFFSET,
            depth=depth,
            left_lip=base_high,
            bottom=base_low,
            right_wall=base_high,
            length_bars=base_len,
        )
        # Prefer the longest flat base that still passes the depth check.
        if best is None or match.length_bars > best.length_bars:
            best = match
    return best


# ---------------------------------------------------------------------------
# Stub detectors (warning-logged, never fire)
# ---------------------------------------------------------------------------


def detect_vcp(bars: pl.DataFrame, *, bar_date: date) -> PatternMatch | None:
    """Stub: VCP (volatility contraction pattern). Not yet implemented."""
    _warn_stub(PATTERN_VCP, bar_date)
    return None


def detect_double_bottom(bars: pl.DataFrame, *, bar_date: date) -> PatternMatch | None:
    """Stub: double-bottom. Not yet implemented."""
    _warn_stub(PATTERN_DOUBLE_BOTTOM, bar_date)
    return None


def detect_three_week_tight(bars: pl.DataFrame, *, bar_date: date) -> PatternMatch | None:
    """Stub: 3-week tight. Not yet implemented."""
    _warn_stub(PATTERN_THREE_WEEK_TIGHT, bar_date)
    return None


def _warn_stub(name: str, bar_date: date) -> None:
    """One-liner debug log; engine relies on returning None, not the log."""
    logger.debug("pattern_stub_skipped pattern=%s bar_date=%s", name, bar_date)


# ---------------------------------------------------------------------------
# Composite detector — used by gates.py N-gate
# ---------------------------------------------------------------------------


def detect_any(
    bars: pl.DataFrame,
    *,
    bar_date: date,
) -> PatternMatch | None:
    """Run every production detector and return the first match.

    Order: cup-with-handle first (deeper, higher conviction), then flat
    base. Stubs are intentionally NOT called from the composite path —
    they exist as named functions for future PRs to drop a real
    implementation in without changing call sites.
    """
    match = detect_cup_with_handle(bars, bar_date=bar_date)
    if match is not None:
        return match
    return detect_flat_base(bars, bar_date=bar_date)


def stub_patterns() -> frozenset[str]:
    """Set of pattern names that are stubbed (not yet implemented)."""
    return _STUB_PATTERNS


__all__ = [
    "CUP_MAX_BARS",
    "CUP_MAX_DEPTH",
    "CUP_MIN_BARS",
    "CUP_MIN_DEPTH",
    "FLAT_MAX_BARS",
    "FLAT_MAX_DEPTH",
    "FLAT_MIN_BARS",
    "HANDLE_MAX_BARS",
    "HANDLE_MAX_DEPTH",
    "HANDLE_MIN_BARS",
    "HANDLE_UPPER_HALF_FRACTION",
    "PATTERN_CUP_HANDLE",
    "PATTERN_DOUBLE_BOTTOM",
    "PATTERN_FLAT_BASE",
    "PATTERN_THREE_WEEK_TIGHT",
    "PATTERN_VCP",
    "PIVOT_OFFSET",
    "PatternMatch",
    "detect_any",
    "detect_cup_with_handle",
    "detect_double_bottom",
    "detect_flat_base",
    "detect_three_week_tight",
    "detect_vcp",
    "stub_patterns",
]
