"""Earnings calendar PIT tests."""

from __future__ import annotations

from datetime import date

from canslim.data.earnings import events_to_frame, in_blackout, next_earnings_after
from canslim.data.fmp_client import EarningsEvent


def test_next_after_basic() -> None:
    cal = events_to_frame(
        [
            EarningsEvent("AAPL", date(2024, 5, 2)),
            EarningsEvent("AAPL", date(2024, 8, 1)),
            EarningsEvent("MSFT", date(2024, 4, 25)),
        ]
    )
    assert next_earnings_after(cal, "AAPL", bar_date=date(2024, 4, 1)) == date(2024, 5, 2)
    assert next_earnings_after(cal, "AAPL", bar_date=date(2024, 5, 3)) == date(2024, 8, 1)
    assert next_earnings_after(cal, "AAPL", bar_date=date(2024, 9, 1)) is None
    assert next_earnings_after(cal, "MSFT", bar_date=date(2024, 1, 1)) == date(2024, 4, 25)


def test_strict_greater_than() -> None:
    cal = events_to_frame([EarningsEvent("AAPL", date(2024, 5, 2))])
    # bar_date == event_date -> not strictly after, so None.
    assert next_earnings_after(cal, "AAPL", bar_date=date(2024, 5, 2)) is None


def test_in_blackout_window() -> None:
    cal = events_to_frame([EarningsEvent("AAPL", date(2024, 5, 14))])
    assert in_blackout(cal, "AAPL", bar_date=date(2024, 5, 1), blackout_days=14) is True
    # 15 days out is outside the 14-day blackout.
    assert in_blackout(cal, "AAPL", bar_date=date(2024, 4, 29), blackout_days=14) is False


def test_dedup_in_events_to_frame() -> None:
    events = [
        EarningsEvent("AAPL", date(2024, 5, 2)),
        EarningsEvent("AAPL", date(2024, 5, 2)),  # duplicate
        EarningsEvent("AAPL", date(2024, 8, 1)),
    ]
    frame = events_to_frame(events)
    assert frame.height == 2


def test_empty_events_to_frame() -> None:
    frame = events_to_frame([])
    assert frame.is_empty()
    assert list(frame.columns) == ["symbol", "event_date"]


def test_next_earnings_on_empty_calendar() -> None:
    empty = events_to_frame([])
    assert next_earnings_after(empty, "AAPL", bar_date=date(2024, 1, 1)) is None


def test_next_earnings_unknown_symbol() -> None:
    cal = events_to_frame([EarningsEvent("AAPL", date(2024, 5, 2))])
    assert next_earnings_after(cal, "NVDA", bar_date=date(2024, 1, 1)) is None


def test_in_blackout_no_upcoming_returns_false() -> None:
    cal = events_to_frame([EarningsEvent("AAPL", date(2024, 1, 1))])
    # bar_date already after the only event -> no blackout.
    assert in_blackout(cal, "AAPL", bar_date=date(2024, 6, 1)) is False


def test_write_calendar_roundtrip(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import polars as pl  # noqa: PLC0415

    from canslim.data.earnings import CALENDAR_COLUMNS, write_calendar  # noqa: PLC0415

    cal = events_to_frame([EarningsEvent("AAPL", date(2024, 5, 2))])
    path = tmp_path / "earnings.parquet"
    write_calendar(path, cal)
    assert path.is_file()
    loaded = pl.read_parquet(path)
    assert dict(loaded.schema) == CALENDAR_COLUMNS
