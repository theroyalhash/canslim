"""Bars parquet cache tests."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl

from canslim.data.alpaca_client import Bar
from canslim.data.bars import (
    bars_to_frame,
    last_cached_date,
    load_bars,
    merge_bars,
    write_bars,
)


def _mk(d: date, close: float, volume: int = 1_000_000) -> Bar:
    return Bar(
        bar_date=d,
        open=close - 0.5,
        high=close + 1.0,
        low=close - 1.0,
        close=close,
        volume=volume,
    )


def test_load_returns_empty_for_missing(tmp_path: Path) -> None:
    out = load_bars(tmp_path, "ZZZZ")
    assert out.is_empty()
    assert list(out.columns) == [
        "bar_date",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "trade_count",
        "vwap",
    ]


def test_write_and_load_roundtrip(tmp_path: Path) -> None:
    bars = [_mk(date(2024, 1, 2), 100.0), _mk(date(2024, 1, 3), 101.0)]
    frame = bars_to_frame(bars)
    write_bars(tmp_path, "AAPL", frame)
    loaded = load_bars(tmp_path, "AAPL")
    assert loaded.height == 2
    assert loaded["close"].to_list() == [100.0, 101.0]


def test_pit_slice_excludes_future(tmp_path: Path) -> None:
    bars = [
        _mk(date(2024, 1, 2), 100.0),
        _mk(date(2024, 1, 3), 101.0),
        _mk(date(2024, 1, 4), 102.0),
    ]
    write_bars(tmp_path, "AAPL", bars_to_frame(bars))
    sliced = load_bars(tmp_path, "AAPL", end=date(2024, 1, 3))
    assert sliced.height == 2
    assert sliced["bar_date"].to_list() == [date(2024, 1, 2), date(2024, 1, 3)]


def test_merge_dedups_and_sorts(tmp_path: Path) -> None:
    existing = bars_to_frame([_mk(date(2024, 1, 2), 100.0), _mk(date(2024, 1, 3), 101.0)])
    incoming = bars_to_frame([_mk(date(2024, 1, 3), 101.5), _mk(date(2024, 1, 4), 103.0)])
    merged = merge_bars(existing, incoming)
    assert merged.height == 3
    assert merged["bar_date"].to_list() == [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)]
    # Incoming should win the duplicate by `keep="last"`.
    assert merged.filter(pl.col("bar_date") == date(2024, 1, 3))["close"].item() == 101.5


def test_last_cached_date_none_when_empty(tmp_path: Path) -> None:
    assert last_cached_date(tmp_path, "NONE") is None


def test_last_cached_date_after_write(tmp_path: Path) -> None:
    bars = [_mk(date(2023, 6, 1), 50.0), _mk(date(2024, 6, 1), 75.0)]
    write_bars(tmp_path, "XYZ", bars_to_frame(bars))
    assert last_cached_date(tmp_path, "XYZ") == date(2024, 6, 1)
