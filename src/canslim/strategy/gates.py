"""CAN SLIM per-symbol gates — C/A/N/S/L/I evaluators.

The M-gate is portfolio-level and lives in `market_state.py`. Universe
numeric filters (min mcap / min price / min $vol / min shares) are
applied PIT in the backtest engine before any per-symbol gate runs.

Each evaluator is a pure function: snapshots/series/canon in -> `GateResult`
out. The engine assembles the per-symbol inputs from precomputed series
(market state, RS table, A/D series, fundamentals snapshot) and the
symbol's local OHLCV bars sliced to `bar_date`.

Reason codes are stable machine-readable strings so the backtest report
can aggregate why entries failed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import polars as pl

from canslim._typing_helpers import to_float
from canslim.data.fmp_client import IncomeStatement, KeyMetric
from canslim.data.fundamentals import (
    FundamentalsSnapshot,
    annual_eps_cagr_3y,
    evaluate_a1_o_neill,
    latest_roe,
    quarterly_eps_yoy,
    quarterly_yoy_acceleration,
    ttm_eps_yoy,
)
from canslim.data.fundamentals_cache import FundamentalsEndpoint, load
from canslim.strategy.ad_rating import ADSnapshot
from canslim.strategy.canon_view import CanonView
from canslim.strategy.patterns import PatternMatch
from canslim.strategy.rs_rating import RSTable

# Minimum bars needed to compute a 50-day rolling average plus today's bar.
_MIN_BARS_FOR_VOL_50D_AVG = 51


@dataclass(frozen=True, slots=True)
class GateResult:
    """Result of a single gate evaluation."""

    name: str
    passed: bool
    reason: str
    value: float | None = None


@dataclass(frozen=True, slots=True)
class EntryContext:
    """Bundle of pre-computed signals the gates consume for a symbol/day."""

    symbol: str
    bar_date: date
    bars_to_date: pl.DataFrame  # symbol OHLCV with bar_date <= entry day, sorted
    fundamentals: FundamentalsSnapshot
    rs_table: RSTable
    ad_snapshot: ADSnapshot | None
    pattern: PatternMatch | None
    # Optional sector ranking signal: True if symbol's GICS sector is in top-N.
    sector_top_ranked: bool | None
    # Per-symbol pulled at engine init when fundamentals snapshot lacks an
    # IncomeStatement-shaped object. We surface the raw cache here so
    # quarterly_eps_yoy / annual_eps_cagr_3y can run via the IncomeStatement
    # path. (We keep both: snapshot for cheap latest reads, cache for math.)
    cache_dir_for_fundamentals: object  # pathlib.Path; typed loosely to avoid cycle


# ---------------------------------------------------------------------------
# C-gate — Current Quarterly EPS
# ---------------------------------------------------------------------------


def evaluate_c(ctx: EntryContext, canon: CanonView) -> GateResult:  # noqa: PLR0911
    """C — Quarterly EPS YoY >= c1 AND (optional) acceleration vs prior Q.

    Multiple early-returns are intentional — each is a distinct failure
    reason the audit log needs to surface.
    """
    cache_dir = ctx.cache_dir_for_fundamentals
    if not isinstance(cache_dir, Path):
        return GateResult("C", False, "c.bad_cache_dir")

    income_q = load(cache_dir, FundamentalsEndpoint.INCOME_QUARTER, ctx.symbol)
    if income_q.is_empty():
        return GateResult("C", False, "c.no_quarterly_income")

    # Reconstruct IncomeStatement-like rows from the parquet.
    rows = _income_frame_to_records(income_q)
    yoy = quarterly_eps_yoy(rows, bar_date=ctx.bar_date)
    if yoy is None:
        return GateResult("C", False, "c.no_yoy")
    if yoy < canon.c.min_eps_yoy_growth:
        return GateResult("C", False, f"c1.eps_yoy={yoy:.4f}<{canon.c.min_eps_yoy_growth:.2f}", yoy)
    if canon.c.require_acceleration:
        accel = quarterly_yoy_acceleration(rows, bar_date=ctx.bar_date)
        if accel is None:
            return GateResult("C", False, "c2.no_accel_history", yoy)
        if not accel:
            return GateResult("C", False, "c2.not_accelerating", yoy)
    return GateResult("C", True, "c.pass", yoy)


# ---------------------------------------------------------------------------
# A-gate — Annual Earnings + Quality
# ---------------------------------------------------------------------------


def evaluate_a(ctx: EntryContext, canon: CanonView) -> GateResult:  # noqa: PLR0911, PLR0912
    """A — 3yr CAGR >= a1, TTM YoY >= a2, ROE >= a3 (latest_roe by period_end).

    Multiple early-returns are intentional — each is a distinct failure
    reason the audit log needs to surface.
    """
    cache_dir = ctx.cache_dir_for_fundamentals
    if not isinstance(cache_dir, Path):
        return GateResult("A", False, "a.bad_cache_dir")

    annual = load(cache_dir, FundamentalsEndpoint.INCOME_ANNUAL, ctx.symbol)
    quarterly = load(cache_dir, FundamentalsEndpoint.INCOME_QUARTER, ctx.symbol)
    if annual.is_empty():
        return GateResult("A", False, "a.no_annual_income")

    annual_rows = _income_frame_to_records(annual)
    # PR15: route A1 through the O'Neill exception clause when the override is
    # active. Default (max_negative_years_in_5y == 0) = literal canon path.
    if canon.a.max_negative_years_in_5y > 0:
        a1 = evaluate_a1_o_neill(
            annual_rows,
            bar_date=ctx.bar_date,
            max_negative_years_in_5y=canon.a.max_negative_years_in_5y,
            require_recent_high_year=canon.a.require_recent_high_year,
            min_cagr_3y=canon.a.min_eps_cagr_3y,
        )
        if not a1.passed:
            return GateResult("A", False, a1.reason, a1.cagr)
        cagr = a1.cagr
        # Invariant: passed=True implies cagr is not None (set on the happy path).
        assert cagr is not None
    else:
        cagr = annual_eps_cagr_3y(
            annual_rows,
            bar_date=ctx.bar_date,
            require_all_positive=canon.a.require_all_positive,
        )
        if cagr is None:
            return GateResult("A", False, "a1.no_cagr")
        if cagr < canon.a.min_eps_cagr_3y:
            return GateResult(
                "A",
                False,
                f"a1.cagr={cagr:.4f}<{canon.a.min_eps_cagr_3y:.2f}",
                cagr,
            )

    if not quarterly.is_empty():
        q_rows = _income_frame_to_records(quarterly)
        ttm = ttm_eps_yoy(q_rows, bar_date=ctx.bar_date)
        if ttm is None:
            return GateResult("A", False, "a2.no_ttm", cagr)
        if ttm < canon.a.min_ttm_eps_yoy:
            return GateResult("A", False, f"a2.ttm={ttm:.4f}<{canon.a.min_ttm_eps_yoy:.2f}", ttm)

    # ROE: prefer key_metrics_annual, fallback to ratios_annual if canon allows.
    km = load(cache_dir, FundamentalsEndpoint.KEY_METRICS_ANNUAL, ctx.symbol)
    roe_value = _latest_roe_from_frame(km, bar_date=ctx.bar_date)
    if roe_value is None and canon.a.roe_fallback_to_ratios:
        ratios = load(cache_dir, FundamentalsEndpoint.RATIOS_ANNUAL, ctx.symbol)
        roe_value = _latest_roe_from_frame(ratios, bar_date=ctx.bar_date)
    if roe_value is None:
        return GateResult("A", False, "a3.no_roe", cagr)
    if roe_value < canon.a.min_roe:
        return GateResult("A", False, f"a3.roe={roe_value:.4f}<{canon.a.min_roe:.2f}", roe_value)
    return GateResult("A", True, "a.pass", cagr)


# ---------------------------------------------------------------------------
# N-gate — New High + Pattern breakout
# ---------------------------------------------------------------------------


def evaluate_n(ctx: EntryContext, canon: CanonView) -> GateResult:
    """N — close within 15% of 52w high AND breakout above pattern pivot.

    Pattern detection happens upstream (engine fills `ctx.pattern`). The
    N-gate fires when today's close >= pivot * (1 + n2_pivot_buffer_pct).
    """
    bars = ctx.bars_to_date
    if bars.is_empty():
        return GateResult("N", False, "n.no_bars")

    lookback = canon.n.lookback_days_52w
    recent = bars.tail(lookback)
    high_52w = to_float(recent["high"].max())
    if high_52w <= 0:
        return GateResult("N", False, "n.bad_52w_high")
    close_today = to_float(bars["close"].tail(1).item())
    distance = (high_52w - close_today) / high_52w
    if distance > canon.n.max_distance_from_high:
        return GateResult(
            "N",
            False,
            f"n1.distance={distance:.4f}>{canon.n.max_distance_from_high:.2f}",
            distance,
        )

    if ctx.pattern is None:
        return GateResult("N", False, "n2.no_pattern", distance)

    trigger = ctx.pattern.pivot * (1.0 + canon.n.pivot_buffer_pct)
    if close_today < trigger:
        return GateResult(
            "N",
            False,
            f"n2.close={close_today:.4f}<trigger={trigger:.4f}",
            close_today,
        )
    return GateResult("N", True, f"n.pass.{ctx.pattern.pattern}", close_today)


# ---------------------------------------------------------------------------
# S-gate — Supply/Demand (breakout volume)
# ---------------------------------------------------------------------------


def evaluate_s(ctx: EntryContext, canon: CanonView) -> GateResult:
    """S — breakout day volume >= s1 * 50d avg volume."""
    bars = ctx.bars_to_date
    if bars.height < _MIN_BARS_FOR_VOL_50D_AVG:
        return GateResult("S", False, "s.short_history")
    vol_today = to_float(bars["volume"].tail(1).item())
    avg_50d = to_float(bars["volume"].tail(51).head(50).mean())
    if avg_50d <= 0:
        return GateResult("S", False, "s.zero_avg_volume")
    ratio = vol_today / avg_50d
    if ratio < canon.s.breakout_volume_multiplier:
        return GateResult(
            "S",
            False,
            f"s1.vol_mult={ratio:.4f}<{canon.s.breakout_volume_multiplier:.2f}",
            ratio,
        )
    return GateResult("S", True, "s.pass", ratio)


# ---------------------------------------------------------------------------
# L-gate — Leader (RS rating)
# ---------------------------------------------------------------------------


def evaluate_l(ctx: EntryContext, canon: CanonView) -> GateResult:
    """L — RS >= canon l1_rs_entry_threshold (sector top-N as bonus signal)."""
    rs = ctx.rs_table.rating(ctx.symbol)
    if rs is None:
        return GateResult("L", False, "l1.no_rs")
    if rs < canon.l_.rs_entry_threshold:
        return GateResult("L", False, f"l1.rs={rs}<{canon.l_.rs_entry_threshold}", float(rs))
    if ctx.sector_top_ranked is False:
        return GateResult("L", False, "l3.sector_not_top_ranked", float(rs))
    return GateResult("L", True, "l.pass", float(rs))


# ---------------------------------------------------------------------------
# I-gate — Institutional Sponsorship (A/D ratio)
# ---------------------------------------------------------------------------


def evaluate_i(ctx: EntryContext, canon: CanonView) -> GateResult:
    """I — A/D ratio >= canon i1_ad_min_ratio (rating B)."""
    snap = ctx.ad_snapshot
    if snap is None or snap.ad_ratio is None:
        return GateResult("I", False, "i1.no_ad")
    if snap.ad_ratio < canon.i.ad_min_ratio:
        return GateResult(
            "I",
            False,
            f"i1.ad_ratio={snap.ad_ratio:.4f}<{canon.i.ad_min_ratio:.2f}",
            snap.ad_ratio,
        )
    return GateResult("I", True, "i.pass", snap.ad_ratio)


# ---------------------------------------------------------------------------
# Composite
# ---------------------------------------------------------------------------


_GATE_ORDER: tuple[str, ...] = ("C", "A", "N", "S", "L", "I")


def evaluate_all(ctx: EntryContext, canon: CanonView) -> tuple[bool, list[GateResult]]:
    """Run C/A/N/S/L/I in fixed order. Short-circuits at first fail."""
    results: list[GateResult] = []
    evaluators = (
        ("C", evaluate_c),
        ("A", evaluate_a),
        ("N", evaluate_n),
        ("S", evaluate_s),
        ("L", evaluate_l),
        ("I", evaluate_i),
    )
    for _, fn in evaluators:
        r = fn(ctx, canon)
        results.append(r)
        if not r.passed:
            return False, results
    return True, results


# ---------------------------------------------------------------------------
# Helpers — IncomeStatement / KeyMetric round-trip from parquet
# ---------------------------------------------------------------------------


def _income_frame_to_records(frame: pl.DataFrame) -> list[IncomeStatement]:
    """Materialise income parquet rows into IncomeStatement-shaped records.

    Returns a list compatible with `quarterly_eps_yoy` / `annual_eps_cagr_3y`
    (they only access `.eps`, `.eps_diluted`, `.period_end`, `.accepted_date`).
    """
    if frame.is_empty():
        return []
    out: list[IncomeStatement] = []
    for r in frame.iter_rows(named=True):
        out.append(
            IncomeStatement(
                symbol=r["symbol"],
                period=r["period_label"],
                period_end=r["period_end"],
                accepted_date=r["accepted_date"],
                fiscal_year=r["fiscal_year"],
                calendar_year=r["calendar_year"],
                eps=r["eps"],
                eps_diluted=r["eps_diluted"],
                revenue=r["revenue"],
                net_income=r["net_income"],
            )
        )
    return out


def _latest_roe_from_frame(frame: pl.DataFrame, *, bar_date: date) -> float | None:
    """Build KeyMetric-like records from a key-metrics/ratios parquet and call latest_roe."""
    if frame.is_empty():
        return None
    records: list[KeyMetric] = []
    for r in frame.iter_rows(named=True):
        records.append(
            KeyMetric(
                symbol=r["symbol"],
                period=r["period_label"],
                period_end=r["period_end"],
                accepted_date=r["accepted_date"],
                roe=r["roe"],
                debt_to_equity=r["debt_to_equity"],
                current_ratio=r["current_ratio"],
                gross_profit_margin=r["gross_profit_margin"],
                operating_profit_margin=r["operating_profit_margin"],
                net_profit_margin=r["net_profit_margin"],
                return_on_assets=r["return_on_assets"],
            )
        )
    return latest_roe(records, bar_date=bar_date)


__all__ = [
    "EntryContext",
    "GateResult",
    "evaluate_a",
    "evaluate_all",
    "evaluate_c",
    "evaluate_i",
    "evaluate_l",
    "evaluate_n",
    "evaluate_s",
]
