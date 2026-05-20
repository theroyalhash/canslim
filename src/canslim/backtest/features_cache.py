"""Read-only loader for the precomputed features cache (Issue #44 Gap 3).

Mirror of the ``fundamentals_cache`` API but for strategy-invariant
bar-derived features (moving averages, slopes, ATR, momentum,
dollar-volume rollups, RS rank). The producer is
``scripts/precompute_features.py`` and writes one parquet per symbol
under ``<cache_dir>/features/<SYMBOL>.parquet``.

PIT semantics: ``features_as_of`` only ever returns rows whose
``date`` column is ``<= bar_date``. The producer is responsible for
not writing future-dated rows; consumers may trust the filter here.

This PR (Gap 3) ships the loader + the producer + tests for both.
It does **NOT** wire the cache into ``engine_scan`` \u2014 that is a
per-variant decision in future PRs (see ``docs/features_cache.md``).
The default canon path keeps recomputing in-place; behaviour is
unchanged.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Final

import polars as pl

FEATURES_DIRNAME: Final[str] = "features"

# Columns the precompute script emits. Future columns are appended;
# existing names are a stable contract for variant code that reads
# from this cache.
FEATURE_COLUMNS: Final[tuple[str, ...]] = (
    "bar_date",
    "ma50",
    "ma200",
    "ma200_slope_50d",
    "atr_14",
    "mom_12_1",
    "dollar_volume_50d",
    "dollar_volume_200d",
    "rs_rank_252",
)


def _path_for(cache_dir: Path, symbol: str) -> Path:
    return cache_dir / FEATURES_DIRNAME / f"{symbol.upper()}.parquet"


def load_features(cache_dir: Path, symbol: str) -> pl.DataFrame | None:
    """Return the per-symbol features frame, or ``None`` if absent.

    Returning ``None`` (rather than raising) keeps the caller's
    cascade tidy: a variant that opt-in consumes features can write
    ``if (feat := load_features(...)) is None: skip``.
    """
    path = _path_for(cache_dir, symbol)
    if not path.exists():
        return None
    return pl.read_parquet(path)


def features_as_of(
    cache_dir: Path,
    symbol: str,
    *,
    bar_date: date,
) -> dict[str, Any] | None:
    """Return the most recent feature row for ``symbol`` at ``bar_date``.

    PIT-safe: rows with ``bar_date`` strictly greater than the
    requested as-of are discarded. Returns ``None`` when the symbol
    has no precomputed file or no row qualifies.
    """
    frame = load_features(cache_dir, symbol)
    if frame is None or frame.is_empty():
        return None
    eligible = frame.filter(pl.col("bar_date") <= bar_date)
    if eligible.is_empty():
        return None
    arg = eligible["bar_date"].arg_max()
    if arg is None:
        # Empty after filter is already handled above; defensive guard.
        return None
    return eligible.row(int(arg), named=True)


__all__ = [
    "FEATURES_DIRNAME",
    "FEATURE_COLUMNS",
    "features_as_of",
    "load_features",
]
