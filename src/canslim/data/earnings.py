"""Earnings calendar PIT accessor (parquet-backed cache).

Storage: `data/fundamentals/earnings_calendar.parquet`.
PIT semantics: `next_earnings_after(symbol, bar_date)` returns the next
scheduled earnings strictly after `bar_date`. We deliberately do NOT
PIT-filter the schedule itself (an analyst's schedule for 2024 may have
been revised in 2023 — we don't store revisions). This is a documented
trade-off: real-world FMP doesn't expose revision history.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

import polars as pl

from canslim.data.fmp_client import EarningsEvent

CALENDAR_COLUMNS: dict[str, pl.DataType] = {
    "symbol": pl.String(),
    "event_date": pl.Date(),
}


def events_to_frame(events: Sequence[EarningsEvent]) -> pl.DataFrame:
    """Convert events to a polars frame, deduped."""
    if not events:
        return pl.DataFrame(schema=CALENDAR_COLUMNS)
    return pl.DataFrame(
        {
            "symbol": [e.symbol for e in events],
            "event_date": [e.event_date for e in events],
        },
        schema=CALENDAR_COLUMNS,
    ).unique(subset=["symbol", "event_date"]).sort(["event_date", "symbol"])


def write_calendar(path, frame: pl.DataFrame) -> None:  # type: ignore[no-untyped-def]
    """Write calendar frame to parquet, creating parent dir as needed."""
    from pathlib import Path as _P  # local import to keep top imports tidy

    p = _P(path) if not isinstance(path, _P) else path
    p.parent.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(p)


def next_earnings_after(
    calendar: pl.DataFrame,
    symbol: str,
    *,
    bar_date: date,
) -> date | None:
    """Earliest scheduled earnings strictly after `bar_date` for `symbol`."""
    if calendar.is_empty():
        return None
    filtered = calendar.filter(
        (pl.col("symbol") == symbol.upper()) & (pl.col("event_date") > bar_date)
    )
    if filtered.is_empty():
        return None
    value = filtered.select(pl.col("event_date").min()).item()
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def in_blackout(
    calendar: pl.DataFrame,
    symbol: str,
    *,
    bar_date: date,
    blackout_days: int = 14,
) -> bool:
    """True iff next earnings date is within `blackout_days` calendar days."""
    nxt = next_earnings_after(calendar, symbol, bar_date=bar_date)
    if nxt is None:
        return False
    return (nxt - bar_date).days <= blackout_days


__all__ = [
    "CALENDAR_COLUMNS",
    "events_to_frame",
    "in_blackout",
    "next_earnings_after",
    "write_calendar",
]
