"""Momentum p90 threshold loader (Issue #47, PR47).

The Pure Momentum variant approximates a top-decile "stocks on the
move" selection without modifying ``engine_scan`` to do a two-pass
ranker. Instead, an offline script (``scripts/precompute_momentum_thresholds``)
walks every per-symbol features parquet, groups by ``bar_date``, and
emits the 90th-percentile of ``mom_12_1`` across the entire universe
per bar to ``<cache_dir>/features/_momentum_p90.parquet``.

This module owns the read-side contract:

* :func:`load_p90_threshold` returns the threshold for a given
  ``bar_date``. Missing parquet -> ``None`` (the variant raises a
  dedicated ``no_threshold`` reason). Bar dates earlier than the
  earliest precomputed row -> ``None`` (PIT-safe; we never invent
  out-of-history thresholds).
* :func:`build_p90_thresholds` is the pure helper called by the
  precompute script — kept here so the script body stays tiny and the
  core logic stays testable without subprocess plumbing.

The data file lives **inside** ``features/`` but is prefixed with
``_`` so the precompute-features producer (which globs ``*.parquet``)
skips it. See ``scripts/precompute_features.py`` and the dunder-prefix
convention there.
"""

from __future__ import annotations

import functools
from datetime import date
from pathlib import Path
from typing import Final

import polars as pl

from canslim.backtest.features_cache import FEATURES_DIRNAME

# File name lives next to per-symbol features parquets, but the
# leading underscore keeps it out of the per-symbol producer glob.
P90_FILENAME: Final[str] = "_momentum_p90.parquet"
P90_PERCENTILE: Final[float] = 0.9


def p90_path(cache_dir: Path) -> Path:
    """Return the canonical path for the precomputed p90 parquet."""
    return cache_dir / FEATURES_DIRNAME / P90_FILENAME


def build_p90_thresholds(features_dir: Path) -> pl.DataFrame:
    """Aggregate per-symbol features into a per-bar p90 mom_12_1 frame.

    Reads every ``<features_dir>/*.parquet`` whose stem does NOT start
    with ``_`` (so the precomputed p90 file itself is skipped), unions
    them on ``bar_date`` + ``mom_12_1``, drops null momentum, and
    returns a frame sorted by ``bar_date`` with one row per date.
    """
    if not features_dir.is_dir():
        return pl.DataFrame(schema={"bar_date": pl.Date(), "p90": pl.Float64()})

    frames: list[pl.DataFrame] = []
    for parquet in sorted(features_dir.glob("*.parquet")):
        if parquet.stem.startswith("_"):
            continue
        df = pl.read_parquet(parquet)
        if "mom_12_1" not in df.columns or "bar_date" not in df.columns:
            continue
        frames.append(df.select(["bar_date", "mom_12_1"]))

    if not frames:
        return pl.DataFrame(schema={"bar_date": pl.Date(), "p90": pl.Float64()})

    combined = pl.concat(frames, how="vertical_relaxed")
    return (
        combined.drop_nulls(subset=["mom_12_1"])
        .group_by("bar_date")
        .agg(pl.col("mom_12_1").quantile(P90_PERCENTILE).alias("p90"))
        .sort("bar_date")
    )


def write_p90_thresholds(cache_dir: Path, frame: pl.DataFrame) -> Path:
    """Write the p90 frame to the canonical path; returns the path."""
    out = p90_path(cache_dir)
    out.parent.mkdir(parents=True, exist_ok=True)
    frame.sort("bar_date").write_parquet(out)
    # Drop the cached frame so the next load sees the new file.
    _load_p90_frame.cache_clear()
    return out


@functools.lru_cache(maxsize=4)
def _load_p90_frame(cache_dir_str: str) -> pl.DataFrame | None:
    """Memoised reader keyed by absolute cache_dir string.

    The frame is small (~1500 rows for a 5-year backtest), so caching
    the whole DataFrame is cheap and avoids re-reading parquet on every
    per-bar call from the variant.
    """
    path = p90_path(Path(cache_dir_str))
    if not path.is_file():
        return None
    return pl.read_parquet(path)


def load_p90_threshold(cache_dir: Path, bar_date: date) -> float | None:
    """Return the precomputed p90 momentum threshold for ``bar_date``.

    Returns ``None`` when:

    * the parquet does not exist (precompute script not run);
    * ``bar_date`` predates the earliest row (PIT-safe — no extrapolation);
    * the row for ``bar_date`` carries a null ``p90``.

    The variant treats ``None`` as a hard fail with a dedicated
    ``mom.no_threshold`` reason so the operator can grep for it.
    """
    frame = _load_p90_frame(str(cache_dir.resolve()))
    if frame is None or frame.is_empty():
        return None
    eligible = frame.filter(pl.col("bar_date") <= bar_date)
    if eligible.is_empty():
        return None
    arg = eligible["bar_date"].arg_max()
    if arg is None:
        return None
    row = eligible.row(int(arg), named=True)
    p90 = row.get("p90")
    if p90 is None:
        return None
    return float(p90)


def clear_p90_cache() -> None:
    """Drop the module-level p90 reader cache. Tests call this."""
    _load_p90_frame.cache_clear()


__all__ = [
    "P90_FILENAME",
    "P90_PERCENTILE",
    "build_p90_thresholds",
    "clear_p90_cache",
    "load_p90_threshold",
    "p90_path",
    "write_p90_thresholds",
]
