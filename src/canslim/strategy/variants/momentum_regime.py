"""Momentum strict regime gate (Issue #56, Stage 1).

Wraps the PR47 SPY-MA200 snapshot with three additional optional
filters:

1. ``spy_ma50_above_ma200`` \u2014 SPY's own 50-day MA must sit above its
   200-day MA (Faber 2007 "golden-cross stack" \u2014 a textbook trend
   confirmation that catches the worst of the post-distribution
   chop while still allowing entries through pullback rallies).
2. ``vix_max`` \u2014 VIX close must sit below the configured ceiling
   (default 25 \u2014 the historical fear / complacency boundary used
   in academic momentum literature, e.g. Antonacci 2014).
3. ``breadth_min`` \u2014 optional, % of stocks above 200MA must sit
   above the floor. Disabled by default because we do not yet ship
   a precomputed breadth feature; the hook is here so a follow-up
   PR can drop it in without touching the variant.

``behavior_when_off`` is a string knob:

* ``"no_new_entries"`` (default) \u2014 the M-gate returns
  ``passed=False`` which short-circuits the entry cascade. Open
  positions are left to their own trailing / hard stops, matching
  the PR55 (and Antonacci) "ride the trend out" semantics.
* ``"exit_all"`` \u2014 reserved. Documented here but not yet wired;
  enabling it requires a portfolio-level exit hook which is a
  separate change (the brief defers it).

The strict path NEVER mutates ``canon.yaml`` and NEVER calls into
the canon M-gate \u2014 it only reuses the SPY OHLCV producer
``compute_market_state`` (also used by PR47).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from canslim.data.bars import load_bars
from canslim.strategy.gates import GateResult
from canslim.strategy.market_state import MarketSnapshot, compute_market_state, snapshot_for

_VIX_SYMBOL = "VIX"
_SPY_MA50_WINDOW = 50  # Faber 2007 / canon canon-default — fast trend filter horizon


@dataclass(frozen=True, slots=True)
class MomentumRegimeParams:
    """Stage-1 regime knobs (Issue #56 \u00a7Stage 1)."""

    m_regime_strict: bool = True
    spy_above_ma200: bool = True
    spy_ma50_above_ma200: bool = True
    vix_max: float | None = 25.0
    breadth_min: float | None = None
    behavior_when_off: str = "no_new_entries"


def _spy_ma50_above_ma200(snapshot: MarketSnapshot, cache_dir: Path) -> bool | None:
    """True if SPY MA50 > MA200 on the snapshot date.

    The canon ``compute_market_state`` producer only emits ``sma200``;
    we reuse the same bars to compute a 50-day mean cheaply per call.
    Returns ``None`` when SPY bars are unavailable so callers can
    distinguish "not enough history" from "below MA50/MA200".
    """
    import polars as pl

    spy_bars = load_bars(cache_dir, "SPY")
    if spy_bars.is_empty():
        return None
    window = (
        spy_bars.sort("bar_date")
        .filter(pl.col("bar_date") <= snapshot.bar_date)
        .tail(_SPY_MA50_WINDOW)
    )
    if window.height < _SPY_MA50_WINDOW:
        return None
    ma50_raw = window["close"].mean()
    if ma50_raw is None or snapshot.spy_sma200 is None:
        return None
    return float(ma50_raw) > float(snapshot.spy_sma200)  # type: ignore[arg-type]


def _vix_close_for(bar_date: date, cache_dir: Path) -> float | None:
    """Look up VIX close at ``bar_date`` via ``data/bars/VIX.parquet``.

    Returns ``None`` if the parquet is absent (operator has not
    sync'd VIX yet) OR the requested bar is missing (weekend / holiday
    / pre-VIX-history). Callers treat ``None`` as ``"vix_unavailable"``.
    """
    import polars as pl

    vix_bars = load_bars(cache_dir, _VIX_SYMBOL)
    if vix_bars.is_empty():
        return None
    row = vix_bars.sort("bar_date").filter(pl.col("bar_date") == bar_date)
    if row.is_empty():
        return None
    close = row["close"].tail(1).item()
    return None if close is None else float(close)


def evaluate_m_strict(  # noqa: PLR0911 -- each early return is a distinct regime failure
    *,
    snapshot: MarketSnapshot,
    regime_params: MomentumRegimeParams,
    cache_dir: Path,
    bar_date: date,
) -> tuple[bool, GateResult]:
    """Strict Stage-1 M-gate cascade.

    Order is intentional: cheap PR47-style MA200 check first, then
    the additional MA50/MA200 / VIX / breadth filters. Each filter
    is fully optional; setting its knob to ``False`` / ``None``
    yields the PR47-equivalent gate.
    """
    if regime_params.spy_above_ma200:
        if snapshot.spy_sma200 is None:
            return False, GateResult(name="M", passed=False, reason="m.regime_unknown")
        if not snapshot.above_sma200:
            return False, GateResult(
                name="M",
                passed=False,
                reason="m.spy_below_ma200",
                value=float(snapshot.spy_close),
            )

    if regime_params.spy_ma50_above_ma200:
        ma50_ok = _spy_ma50_above_ma200(snapshot, cache_dir)
        if ma50_ok is None:
            return False, GateResult(
                name="M",
                passed=False,
                reason="m.ma50_unavailable",
            )
        if not ma50_ok:
            return False, GateResult(
                name="M",
                passed=False,
                reason="m.ma50_below_ma200",
            )

    if regime_params.vix_max is not None:
        vix_close = _vix_close_for(bar_date, cache_dir)
        if vix_close is None:
            # Graceful fallback when the operator has not sync'd VIX
            # yet: hard fail with a dedicated reason so the audit
            # surfaces the gap. Set ``vix_max=None`` in the YAML to
            # opt out of the check entirely.
            return False, GateResult(
                name="M",
                passed=False,
                reason="m.vix_unavailable",
            )
        if vix_close > regime_params.vix_max:
            return False, GateResult(
                name="M",
                passed=False,
                reason="m.vix_high",
                value=vix_close,
            )

    # Breadth is reserved \u2014 the hook is here so a follow-up PR can
    # drop in a precomputed breadth feature without rewiring the
    # cascade. The default config leaves ``breadth_min=None`` so the
    # branch is unreachable in PR56 acceptance runs.
    if regime_params.breadth_min is not None:
        return False, GateResult(
            name="M",
            passed=False,
            reason="m.breadth_unavailable",
        )

    return True, GateResult(
        name="M",
        passed=True,
        reason="m.regime_on_strict",
        value=float(snapshot.spy_close),
    )


def regime_open_on_bar(
    *,
    snapshot: MarketSnapshot,
    regime_params: MomentumRegimeParams,
    cache_dir: Path,
    bar_date: date,
) -> bool:
    """Boolean alias for :func:`evaluate_m_strict`'s pass status.

    Useful for portfolio-level callers (e.g. ``behavior_when_off``
    futures) that want a bare True/False without the GateResult.
    """
    if not regime_params.m_regime_strict:
        return True
    passed, _ = evaluate_m_strict(
        snapshot=snapshot,
        regime_params=regime_params,
        cache_dir=cache_dir,
        bar_date=bar_date,
    )
    return passed


# Suppress unused-import nags \u2014 ``compute_market_state`` is the
# canonical SPY producer used by every variant; documenting the
# coupling here keeps future readers honest about who owns it.
_ = compute_market_state, snapshot_for


__all__ = [
    "MomentumRegimeParams",
    "evaluate_m_strict",
    "regime_open_on_bar",
]
