"""Precompute strategy-invariant features for the bars cache (Issue #44 Gap 3).

Writes one parquet per symbol at ``<cache_dir>/features/<SYMBOL>.parquet``
with the columns enumerated in
:data:`canslim.backtest.features_cache.FEATURE_COLUMNS`. The producer
is intentionally simple: per-symbol pure polars rolling-window ops,
PIT-safe by construction (every value at row ``i`` derives only from
bars at row indexes ``<= i``).

The cache is **opt-in** for variants \u2014 the default canon path keeps
recomputing in-place. This script ships the producer so future
variant PRs can consume the cache without paying the precompute
cost as part of their CI.

Idempotency
-----------

The script overwrites the output parquet whole. There is no
incremental-append mode yet; a future PR may add ``--since-date`` to
only recompute trailing rows. For the Phase 4 one-shot
(~2-3h on the VPS), overwriting is fine and avoids merge-bug risk.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import polars as pl

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from canslim.backtest.features_cache import (  # noqa: E402
    FEATURE_COLUMNS,
    FEATURES_DIRNAME,
)
from canslim.data.bars import load_bars  # noqa: E402

# Rolling-window lengths. Hard-coded \u2014 changes require a producer-side
# version bump and a consumer-side discovery rule, both deferred.
_MA50_BARS = 50
_MA200_BARS = 200
_ATR_BARS = 14
_MOM_LOOKBACK_BARS = 252  # 12-1 momentum: close[t-21] / close[t-252] - 1
_MOM_SKIP_BARS = 21
_RS_BARS = 252


def compute_features(bars: pl.DataFrame) -> pl.DataFrame:
    """Build the per-symbol feature frame from raw OHLCV bars.

    The input must carry columns ``bar_date, open, high, low, close,
    volume`` sorted ascending by ``bar_date``. The output carries
    every column in :data:`FEATURE_COLUMNS` plus ``bar_date`` first.
    Insufficient-history rows hold ``null`` for the offending column;
    callers should filter for the columns they actually consume.
    """
    if bars.is_empty():
        return pl.DataFrame(schema={col: pl.Float64 for col in FEATURE_COLUMNS})

    frame = bars.sort("bar_date")
    close = pl.col("close")
    dollar_vol = (pl.col("close") * pl.col("volume")).alias("_dv")
    enriched = frame.with_columns(dollar_vol)

    # MA50 / MA200 simple moving averages of close.
    enriched = enriched.with_columns(
        [
            close.rolling_mean(window_size=_MA50_BARS).alias("ma50"),
            close.rolling_mean(window_size=_MA200_BARS).alias("ma200"),
        ]
    )
    # MA200 slope over the last 50 bars: (ma200[t] - ma200[t-50]) / ma200[t-50].
    enriched = enriched.with_columns(
        (
            (pl.col("ma200") - pl.col("ma200").shift(_MA50_BARS))
            / pl.col("ma200").shift(_MA50_BARS)
        ).alias("ma200_slope_50d")
    )
    # ATR(14) on true range = max(high-low, |high-prev_close|, |low-prev_close|).
    prev_close = close.shift(1)
    tr = pl.max_horizontal(
        pl.col("high") - pl.col("low"),
        (pl.col("high") - prev_close).abs(),
        (pl.col("low") - prev_close).abs(),
    )
    enriched = enriched.with_columns(
        tr.rolling_mean(window_size=_ATR_BARS).alias("atr_14")
    )
    # 12-1 momentum: close 1 month ago divided by close 12 months ago, minus 1.
    enriched = enriched.with_columns(
        (close.shift(_MOM_SKIP_BARS) / close.shift(_MOM_LOOKBACK_BARS) - 1).alias(
            "mom_12_1"
        )
    )
    # 50d and 200d dollar-volume sums (mean times window for stability vs sum).
    enriched = enriched.with_columns(
        [
            pl.col("_dv").rolling_mean(window_size=50).alias("dollar_volume_50d"),
            pl.col("_dv").rolling_mean(window_size=200).alias("dollar_volume_200d"),
        ]
    )
    # Per-symbol RS-rank placeholder: 252-bar trailing return rank within
    # this symbol's own history. The cross-sectional RS table is built
    # elsewhere (canslim.strategy.rs_rating). Variants that want the
    # cross-section read that path; we precompute the per-symbol piece
    # so a variant can compose them cheaply.
    rs_return = (close / close.shift(_RS_BARS) - 1).alias("rs_rank_252")
    enriched = enriched.with_columns(rs_return)

    columns = ["bar_date", *FEATURE_COLUMNS[1:]]
    return enriched.select(columns)


def _write_symbol(
    cache_dir: Path,
    symbol: str,
    *,
    start: date | None,
    end: date | None,
    force: bool,
) -> tuple[str, int, str]:
    """Compute and write features for one symbol. Returns (sym, n_rows, status)."""
    bars = load_bars(cache_dir, symbol)
    if bars.is_empty():
        return symbol, 0, "no_bars"
    if start is not None:
        bars = bars.filter(pl.col("bar_date") >= start)
    if end is not None:
        bars = bars.filter(pl.col("bar_date") <= end)
    if bars.is_empty():
        return symbol, 0, "no_bars_after_window"
    out_path = cache_dir / FEATURES_DIRNAME / f"{symbol.upper()}.parquet"
    if out_path.exists() and not force:
        return symbol, 0, "skipped_exists"
    features = compute_features(bars)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    features.write_parquet(out_path)
    return symbol, features.height, "ok"


def _parse_symbols(args: argparse.Namespace) -> list[str]:
    if args.symbols_file is not None:
        lines = Path(args.symbols_file).read_text(encoding="utf-8").splitlines()
        return [
            ln.strip().upper()
            for ln in lines
            if ln.strip() and not ln.startswith("#")
        ]
    if args.symbols is not None:
        return [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    raise SystemExit("error: pass --symbols-file OR --symbols")


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="precompute_features",
        description=(
            "Precompute strategy-invariant features for all universe "
            "symbols (Issue #44 Gap 3). One parquet per symbol under "
            "<cache_dir>/features/. Idempotent; --force re-writes."
        ),
    )
    p.add_argument("--cache-dir", type=Path, required=True)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--symbols-file", type=Path, default=None)
    src.add_argument("--symbols", type=str, default=None)
    p.add_argument(
        "--start",
        type=date.fromisoformat,
        default=None,
        help="Inclusive earliest bar to include. Default: full history.",
    )
    p.add_argument(
        "--end",
        type=date.fromisoformat,
        default=None,
        help="Inclusive latest bar to include. Default: full history.",
    )
    p.add_argument(
        "--concurrency",
        type=int,
        default=1,
        help="Reserved \u2014 the current implementation is serial. Accepted for forward CLI compat.",
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing per-symbol parquet (default: skip).",
    )
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    symbols = _parse_symbols(args)
    if not symbols:
        print("error: empty symbol list", file=sys.stderr)
        return 2
    results: list[tuple[str, int, str]] = []
    for sym in symbols:
        results.append(
            _write_symbol(
                args.cache_dir,
                sym,
                start=args.start,
                end=args.end,
                force=args.force,
            )
        )
        print(f"  {results[-1][0]}: {results[-1][1]} rows ({results[-1][2]})")
    n_ok = sum(1 for _, _, status in results if status == "ok")
    print(f"wrote features for {n_ok}/{len(results)} symbols")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
