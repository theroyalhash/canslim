"""Phase 2 GATE check: verify the universe is genuinely survivorship-free.

Run AFTER `scripts/sync_bars.py` populates the bars cache. The check is:

    n_truly_delisted = count(symbol where last_bar_date < end_date - 30 days)
    PASS if n_truly_delisted >= MIN_DELISTED (default 500)

The previous metric used `alpaca_status == 'inactive'` which is poisoned by
SPAC units / preferreds that linger as inactive without ever being real
common-stock listings. This script measures the property we actually care
about: did we capture enough real-world delistings to make the backtest
survivorship-free?

Usage:
  python -m scripts.verify_universe \\
      --universe data/universe/universe.parquet \\
      --cache-dir data \\
      --end 2026-05-01
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

import structlog

from canslim.data.bars import last_cached_date
from canslim.universe.builder import load_universe
from scripts._bootstrap import load_env

log = structlog.get_logger(__name__)

# Phase 2 GATE: we need >=500 genuinely-delisted tickers between 2015 and end.
MIN_TRULY_DELISTED = 500

# Window: a ticker counts as "truly delisted" if its last cached bar is more
# than 30 calendar days before the end date (long enough to rule out routine
# trading halts or weekends).
DELIST_LOOKBACK_DAYS = 30


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Verify universe survivorship-free GATE.")
    p.add_argument("--universe", type=Path, default=Path("data/universe/universe.parquet"))
    p.add_argument("--cache-dir", type=Path, default=Path("data"))
    p.add_argument("--end", type=date.fromisoformat, default=date.today())
    p.add_argument("--min-delisted", type=int, default=MIN_TRULY_DELISTED)
    p.add_argument(
        "--lookback-days",
        type=int,
        default=DELIST_LOOKBACK_DAYS,
        help="Days before --end without bars that count as 'delisted'.",
    )
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])
    load_env()

    universe = load_universe(args.universe)
    if universe.is_empty():
        log.error("verify_universe.empty", path=str(args.universe))
        return 2

    cutoff = args.end - timedelta(days=args.lookback_days)
    log.info(
        "verify_universe.start",
        universe_path=str(args.universe),
        cache_dir=str(args.cache_dir),
        end=args.end.isoformat(),
        cutoff=cutoff.isoformat(),
        min_required=args.min_delisted,
    )

    # Cross-reference the universe with cached bars to find genuine delistings.
    symbols = universe["symbol"].to_list()
    truly_delisted: list[tuple[str, date | None]] = []
    has_bars = 0
    no_bars = 0
    for sym in symbols:
        last = last_cached_date(args.cache_dir, sym)
        if last is None:
            no_bars += 1
            continue
        has_bars += 1
        if last < cutoff:
            truly_delisted.append((sym, last))

    n_delisted = len(truly_delisted)
    # Year buckets for distribution sanity (helps spot 2015-only or 2024-only skew).
    year_buckets: dict[int, int] = {}
    for _, last in truly_delisted:
        if last is not None:
            year_buckets[last.year] = year_buckets.get(last.year, 0) + 1

    sample = [(s, str(d)) for s, d in truly_delisted[:25]]
    log.info(
        "verify_universe.summary",
        n_universe=universe.height,
        n_with_bars=has_bars,
        n_without_bars=no_bars,
        n_truly_delisted=n_delisted,
        year_distribution=dict(sorted(year_buckets.items())),
        sample_delisted=sample,
    )

    if n_delisted >= args.min_delisted:
        log.info(
            "verify_universe.GATE_PASS",
            n_truly_delisted=n_delisted,
            min_required=args.min_delisted,
        )
        return 0

    log.error(
        "verify_universe.GATE_FAIL",
        n_truly_delisted=n_delisted,
        min_required=args.min_delisted,
        hint=(
            "Either sync_bars has not finished, or the universe lost too many "
            "delisted symbols upstream. Check build_universe.symbol_prefilter "
            "and build_universe.profiles_progress logs."
        ),
    )
    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
