"""Bar parquet cache + PIT slicing.

Storage: `data/bars/{symbol}.parquet` (gitignored). Each row carries the
OHLCV plus the bar_date as the natural key. Cache files are append-only
in semantics — we union with new bars and drop duplicates.

PIT rule: `load_bars(symbol, end=d)` MUST NEVER return bars with
`bar_date > d`. This is enforced by the slice in `load_bars` and verified
by Hypothesis property tests.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl

if TYPE_CHECKING:
    from canslim.data.alpaca_client import Bar


BARS_COLUMNS: dict[str, pl.DataType] = {
    "bar_date": pl.Date(),
    "open": pl.Float64(),
    "high": pl.Float64(),
    "low": pl.Float64(),
    "close": pl.Float64(),
    "volume": pl.Int64(),
    "trade_count": pl.Int64(),
    "vwap": pl.Float64(),
}


def bars_path(cache_dir: Path, symbol: str) -> Path:
    """Path to the parquet cache for `symbol` under `cache_dir`."""
    return cache_dir / "bars" / f"{symbol.upper()}.parquet"


def empty_bars_frame() -> pl.DataFrame:
    """An empty bars DataFrame with canonical dtypes."""
    return pl.DataFrame(schema=BARS_COLUMNS)


def bars_to_frame(bars: list[Bar]) -> pl.DataFrame:
    """Convert a list of Bar dataclasses to a polars DataFrame."""
    if not bars:
        return empty_bars_frame()
    return pl.DataFrame(
        {
            "bar_date": [b.bar_date for b in bars],
            "open": [b.open for b in bars],
            "high": [b.high for b in bars],
            "low": [b.low for b in bars],
            "close": [b.close for b in bars],
            "volume": [b.volume for b in bars],
            "trade_count": [b.trade_count for b in bars],
            "vwap": [b.vwap for b in bars],
        },
        schema=BARS_COLUMNS,
    ).sort("bar_date")


def write_bars(cache_dir: Path, symbol: str, frame: pl.DataFrame) -> Path:
    """Write (overwrite) bars to parquet. Returns the path written."""
    path = bars_path(cache_dir, symbol)
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.sort("bar_date").write_parquet(path)
    return path


def merge_bars(existing: pl.DataFrame, new: pl.DataFrame) -> pl.DataFrame:
    """Union two bars frames, drop duplicates by `bar_date`, sort ascending."""
    if existing.is_empty():
        return new.sort("bar_date")
    if new.is_empty():
        return existing.sort("bar_date")
    return (
        pl.concat([existing, new], how="vertical")
        .unique(subset=["bar_date"], keep="last")
        .sort("bar_date")
    )


def load_bars(
    cache_dir: Path,
    symbol: str,
    *,
    end: date | None = None,
) -> pl.DataFrame:
    """Load cached bars; if `end` is given, return only rows with bar_date <= end.

    PIT-safe: rows with bar_date > end are dropped. Returns an empty frame
    when no cache exists yet.
    """
    path = bars_path(cache_dir, symbol)
    if not path.is_file():
        return empty_bars_frame()
    frame = pl.read_parquet(path)
    if end is not None:
        frame = frame.filter(pl.col("bar_date") <= end)
    return frame.sort("bar_date")


def last_cached_date(cache_dir: Path, symbol: str) -> date | None:
    """Return the latest bar_date in the cache, or None if no cache."""
    frame = load_bars(cache_dir, symbol)
    if frame.is_empty():
        return None
    value = frame.select(pl.col("bar_date").max()).item()
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


__all__ = [
    "BARS_COLUMNS",
    "bars_path",
    "bars_to_frame",
    "empty_bars_frame",
    "last_cached_date",
    "load_bars",
    "merge_bars",
    "write_bars",
]
