"""Entry-candidate scan: cheap filters first, then expensive gate path.

Called once per bar by the engine. For each symbol alive on `bar_date`:

  1. Skip if already held or blacklisted.
  2. Apply cheap universe numeric filters (price, $vol, shares).
  3. Skip if RS < canon entry threshold (RS table is precomputed
     weekly, so this is a dict lookup).
  4. Detect a chart pattern; skip if none.
  5. Load PIT fundamentals + A/D snapshot.
  6. Run full C/A/N/S/L/I gates.

Returns the (symbol, pivot) list for positions that pass everything.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl

from canslim.backtest.data_prep import (
    SymbolBundle,
    latest_row_at,
    passes_universe_numeric,
    slice_to_date,
)
from canslim.backtest.probe_ca_fails import CAFailSink
from canslim.backtest.scan_counters import ScanCounters
from canslim.data.fundamentals import as_of as fundamentals_as_of
from canslim.strategy.ad_rating import snapshot_for as ad_snapshot_for
from canslim.strategy.canon_view import CanonView
from canslim.strategy.gates import EntryContext
from canslim.strategy.patterns import PatternMatch, detect_any
from canslim.strategy.portfolio import Portfolio
from canslim.strategy.rs_rating import RSTable
from canslim.strategy.variants import CanonStrategy, StrategyVariant
from canslim.universe.runtime_filter import UniverseFilterFn

# Module-level singleton so the default path pays zero per-call
# construction cost. ``CanonStrategy`` is a thin adapter over
# ``evaluate_all`` so sharing one instance across the engine has no
# behavioural consequence — the variant is stateless.
_DEFAULT_VARIANT: StrategyVariant = CanonStrategy()


def scan_candidates(  # noqa: PLR0912, PLR0915 — single linear cascade; splitting hurts clarity
    *,
    bar_date: date,
    cache_dir: Path,
    canon: CanonView,
    portfolio: Portfolio,
    bundles: dict[str, SymbolBundle],
    rs_table: RSTable,
    counters: ScanCounters | None = None,
    arm_buffer: list[tuple[str, PatternMatch]] | None = None,
    ca_fail_sink: CAFailSink | None = None,
    window_label: str = "",
    strategy_variant: StrategyVariant | None = None,
    universe_filter: UniverseFilterFn | None = None,
) -> list[tuple[str, float]]:
    """Run the gate pipeline and return (symbol, pivot) for entries.

    When ``counters`` is provided, the cascade increments it at every
    rejection point (PR31). Callers that do not care about the funnel
    can leave it as ``None`` — a local instance is allocated and
    discarded so existing behaviour and return signature stay intact.

    When ``arm_buffer`` is provided (PR32b), every symbol that passed
    alive+universe+RS+pattern+C+A+N1 but failed N2 specifically (i.e.
    close below the pivot trigger) is appended as ``(symbol, pattern)``
    so the engine can arm a setup for a later breakout day. N1 fails
    (too far from 52w high) and earlier short-circuits are NOT captured
    — they are not near-miss breakouts.

    When ``ca_fail_sink`` is provided (Issue #38 probe), every C or A
    gate failure is streamed to that sink with the failing ``reason``
    and ``value`` (already populated by evaluate_c / evaluate_a).
    ``window_label`` is embedded in each row so a single probe run can
    carry IS and OOS in the same CSV. Strictly diagnostic: when the
    sink is ``None`` (production path) no extra branch fires and
    behaviour is bit-identical to PR32d.
    """
    if counters is None:
        counters = ScanCounters()
    out: list[tuple[str, float]] = []
    for sym, bundle in bundles.items():
        if bar_date not in bundle.alive_dates:
            counters.not_alive += 1
            continue
        # Issue #44 Gap 2 — PIT runtime universe filter. Evaluated
        # after the alive check (cheapest first) and before the
        # already-held / blacklisted checks because filter rejects are
        # a property of the symbol+bar regardless of portfolio state.
        if universe_filter is not None and not universe_filter(sym, bar_date):
            counters.universe_filter_rejected += 1
            continue
        if sym in portfolio.positions:
            counters.already_held += 1
            continue
        if portfolio.is_blacklisted(sym, bar_date):
            counters.blacklisted += 1
            continue
        row = latest_row_at(bundle, bar_date)
        if row is None:
            counters.no_row += 1
            continue
        if not passes_universe_numeric(
            bar_date=bar_date,
            row=row,
            min_price=canon.universe.min_price_usd,
            min_dollar_volume_50d=canon.universe.min_avg_daily_dollar_volume_50d_usd,
            min_avg_shares_50d=canon.universe.min_avg_daily_shares_50d,
        ):
            counters.fail_universe += 1
            continue
        # PR52 — the L-gate upstream pre-filter is now variant-aware.
        # Each variant declares ``l_rs_threshold`` on its class; canon
        # variants keep the canon.yaml threshold (85), relaxed variants
        # (breakout52w = 70) let more symbols through. ``canon.yaml`` is
        # NOT mutated — the canon L-gate itself still reads
        # ``canon.l_.rs_entry_threshold`` inside ``evaluate_l``; we only
        # mirror the value on the variant class so the upstream filter
        # has a single source per variant.
        variant = strategy_variant or _DEFAULT_VARIANT
        rs = rs_table.rating(sym)
        if rs is None or rs < variant.l_rs_threshold:
            counters.fail_rs += 1
            continue
        bars_sliced = slice_to_date(bundle, bar_date)
        # PR52 — canonical pattern pre-filter is also variant-aware.
        # Variants that self-validate the entry signal (52-week
        # breakout, pure momentum-by-design — see each variant's class
        # comment) skip ``detect_any`` and run with ``ctx.pattern=None``.
        # The variant body is responsible for any pattern-like check.
        pattern: PatternMatch | None
        if variant.requires_canonical_pattern:
            pattern = detect_any(bars_sliced, bar_date=bar_date)
            if pattern is None:
                counters.no_pattern += 1
                continue
        else:
            pattern = None
        fundamentals = fundamentals_as_of(cache_dir, sym, bar_date=bar_date)
        ad_snap = ad_snapshot_for(bundle.bars, bar_date)
        ad_row = bundle.bars.filter(pl.col("bar_date") == bar_date)
        _ = ad_row  # kept for parity with engine pre-split; harmless
        ctx = EntryContext(
            symbol=sym,
            bar_date=bar_date,
            bars_to_date=bars_sliced,
            fundamentals=fundamentals,
            rs_table=rs_table,
            ad_snapshot=ad_snap,
            pattern=pattern,
            sector_top_ranked=None,
            cache_dir_for_fundamentals=cache_dir,
        )
        passed, results = variant.evaluate_entry(ctx, canon)
        if passed:
            counters.pass_all += 1
            # PR52 — when the canonical pattern was skipped, fall back
            # to today's close as the pivot. EntryOrder semantics treat
            # ``pivot`` as the reference price for fill + add-on
            # triggers; for a 52-week breakout that reference is the
            # close on the breakout bar.
            pivot_price = (
                pattern.pivot if pattern is not None else float(row["close"])  # type: ignore[arg-type]
            )
            out.append((sym, pivot_price))
        else:
            counters.fail_gates += 1
            # ``evaluate_all`` short-circuits at the first non-passing
            # gate; that result is always the last element of ``results``.
            if results:
                last = results[-1]
                counters.record_gate_failure(last.name)
                # PR32b — capture N2-only fails (pattern is intact, close
                # is below the breakout trigger). ``reason`` is set by
                # ``evaluate_n`` to e.g. "n2.close=99.50<trigger=100.10".
                # N1 fails (too far from 52w high) and gates upstream of
                # N (C/A) are not near-miss breakouts — do not arm them.
                if (
                    arm_buffer is not None
                    and last.name == "N"
                    and last.reason.startswith("n2.close")
                    and pattern is not None
                ):
                    # PR52 — only canonical-pattern variants can hit
                    # the N gate; ``pattern is not None`` is a
                    # belt-and-braces guard so the arm-buffer schema
                    # stays ``tuple[str, PatternMatch]``.
                    arm_buffer.append((sym, pattern))
                # Issue #38 probe — stream the C/A fail tuple to the
                # diagnostic sink. ``last.value`` is already populated
                # by evaluate_c / evaluate_a (None for no-data reasons,
                # the failing metric for parametric reasons).
                if ca_fail_sink is not None and last.name in ("C", "A"):
                    ca_fail_sink.write(
                        bar_date=bar_date,
                        window=window_label,
                        symbol=sym,
                        letter=last.name,
                        reason=last.reason,
                        metric_value=last.value,
                    )
    return out


__all__ = [
    "scan_candidates",
]
