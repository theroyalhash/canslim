"""Tests for per-endpoint fundamentals cache (PR12).

Coverage targets:
  - Schema roundtrip per endpoint
  - PIT fallback when acceptedDate is missing
  - Restatement dedup keeps both rows (different accepted_date preserved)
  - Refresh idempotence (re-fetch identical rows does not grow the cache)
"""

from __future__ import annotations

import dataclasses
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from canslim.data.fmp_client import IncomeStatement, KeyMetric
from canslim.data.fundamentals_cache import (
    INCOME_COLUMNS,
    KEY_METRICS_COLUMNS,
    PIT_FALLBACK_DAYS,
    FundamentalsEndpoint,
    clear_load_cache,
    income_rows_to_frame,
    income_to_rows,
    load,
    merge,
    metrics_rows_to_frame,
    metrics_to_rows,
    parquet_path,
    sync_endpoint_frame,
    write,
)


@pytest.fixture(autouse=True)
def _isolate_load_cache() -> Generator[None, None, None]:
    """The module-level load cache persists across tests; clear before and after."""
    clear_load_cache()
    yield
    clear_load_cache()


# --- helpers ----------------------------------------------------------------


def _income(
    *,
    symbol: str = "AAPL",
    period_end: date,
    accepted: datetime | None,
    eps: float | None = 1.0,
    period: str = "Q1",
) -> IncomeStatement:
    return IncomeStatement(
        symbol=symbol,
        period_end=period_end,
        accepted_date=accepted if accepted is not None else datetime(1900, 1, 1, tzinfo=UTC),
        period=period,
        calendar_year=period_end.year,
        fiscal_year=period_end.year,
        eps=eps,
        eps_diluted=eps,
        revenue=1.0,
        net_income=0.5,
    )


# --- schema / roundtrip ------------------------------------------------------


def test_income_quarter_roundtrip(tmp_path: Path) -> None:
    rows = income_to_rows(
        [_income(period_end=date(2024, 3, 31), accepted=datetime(2024, 5, 2, tzinfo=UTC))],
        endpoint=FundamentalsEndpoint.INCOME_QUARTER,
        fetched_at=datetime(2024, 6, 1, tzinfo=UTC),
    )
    frame = income_rows_to_frame(rows)
    write(tmp_path, FundamentalsEndpoint.INCOME_QUARTER, "AAPL", frame)

    path = parquet_path(tmp_path, FundamentalsEndpoint.INCOME_QUARTER, "AAPL")
    assert path.is_file()

    loaded = load(tmp_path, FundamentalsEndpoint.INCOME_QUARTER, "AAPL")
    assert dict(loaded.schema) == INCOME_COLUMNS
    assert loaded.height == 1
    assert loaded["pit_estimated"].to_list() == [False]
    assert loaded["period_type"].to_list() == ["Q"]


def test_income_annual_period_type_is_annual(tmp_path: Path) -> None:
    rows = income_to_rows(
        [_income(period_end=date(2023, 12, 31), accepted=datetime(2024, 3, 1, tzinfo=UTC))],
        endpoint=FundamentalsEndpoint.INCOME_ANNUAL,
        fetched_at=datetime(2024, 6, 1, tzinfo=UTC),
    )
    frame = income_rows_to_frame(rows)
    write(tmp_path, FundamentalsEndpoint.INCOME_ANNUAL, "AAPL", frame)
    loaded = load(tmp_path, FundamentalsEndpoint.INCOME_ANNUAL, "AAPL")
    assert loaded["period_type"].to_list() == ["A"]


def test_metrics_annual_roundtrip(tmp_path: Path) -> None:
    km = KeyMetric(
        symbol="AAPL",
        period_end=date(2023, 12, 31),
        period="FY",
        roe=0.31,
        accepted_date=datetime(2024, 3, 1, tzinfo=UTC),
        debt_to_equity=1.5,
        gross_profit_margin=0.45,
        operating_profit_margin=0.30,
        net_profit_margin=0.25,
        return_on_assets=0.21,
        current_ratio=1.1,
    )
    rows = metrics_to_rows(
        [km],
        endpoint=FundamentalsEndpoint.KEY_METRICS_ANNUAL,
        fetched_at=datetime(2024, 6, 1, tzinfo=UTC),
    )
    frame = metrics_rows_to_frame(rows)
    write(tmp_path, FundamentalsEndpoint.KEY_METRICS_ANNUAL, "AAPL", frame)

    loaded = load(tmp_path, FundamentalsEndpoint.KEY_METRICS_ANNUAL, "AAPL")
    assert dict(loaded.schema) == KEY_METRICS_COLUMNS
    assert loaded.height == 1
    assert loaded["roe"].to_list() == [0.31]
    assert loaded["debt_to_equity"].to_list() == [1.5]
    assert loaded["period_type"].to_list() == ["A"]


def test_ratios_annual_roundtrip(tmp_path: Path) -> None:
    km = KeyMetric(
        symbol="AAPL",
        period_end=date(2023, 12, 31),
        period="FY",
        roe=None,
        accepted_date=datetime(2024, 3, 1, tzinfo=UTC),
        debt_to_equity=1.4,
        gross_profit_margin=0.46,
    )
    rows = metrics_to_rows(
        [km],
        endpoint=FundamentalsEndpoint.RATIOS_ANNUAL,
        fetched_at=datetime(2024, 6, 1, tzinfo=UTC),
    )
    write(
        tmp_path,
        FundamentalsEndpoint.RATIOS_ANNUAL,
        "AAPL",
        metrics_rows_to_frame(rows),
    )
    loaded = load(tmp_path, FundamentalsEndpoint.RATIOS_ANNUAL, "AAPL")
    assert loaded["period_type"].to_list() == ["A"]
    assert loaded["debt_to_equity"].to_list() == [1.4]


def test_load_missing_returns_empty_with_schema(tmp_path: Path) -> None:
    out = load(tmp_path, FundamentalsEndpoint.INCOME_QUARTER, "ZZZZ")
    assert out.is_empty()
    assert dict(out.schema) == INCOME_COLUMNS


def test_endpoint_enum_starter_inventory_only() -> None:
    """PR12.1 guard: enum must only contain endpoints available on FMP
    Starter. `?period=quarter` on key-metrics / ratios returns 402.
    """
    values = {e.value for e in FundamentalsEndpoint}
    assert values == {
        "income_quarter",
        "income_annual",
        "key_metrics_annual",
        "ratios_annual",
    }
    assert "key_metrics_quarter" not in values
    assert "ratios_quarter" not in values


# --- PIT fallback ------------------------------------------------------------


def test_pit_fallback_estimates_45_days(tmp_path: Path) -> None:
    """When IncomeStatement.accepted_date is the sentinel `period_end midnight`
    (i.e. missing), the cache row must mark pit_estimated=True and set
    accepted_date = period_end + 45 days.
    """
    # Build a row from the FMP layer with accepted_date == period_end midnight
    # (the way our normaliser surfaces an "unknown" timestamp). The cache
    # `_pit_anchor` only treats None as missing; so to exercise the fallback
    # we manually construct an IncomeStatement whose accepted_date is None.
    # Since the dataclass is frozen with non-Optional, we patch via a thin
    # subclass.
    period_end = date(2008, 9, 30)
    base = _income(period_end=period_end, accepted=datetime(2008, 10, 30, tzinfo=UTC))
    is_none = dataclasses.replace(base)  # frozen copy
    object.__setattr__(is_none, "accepted_date", None)

    rows = income_to_rows(
        [is_none],
        endpoint=FundamentalsEndpoint.INCOME_QUARTER,
        fetched_at=datetime(2024, 6, 1, tzinfo=UTC),
    )
    assert rows[0].pit_estimated is True
    expected = datetime.combine(period_end, datetime.min.time(), tzinfo=UTC) + timedelta(
        days=PIT_FALLBACK_DAYS
    )
    assert rows[0].accepted_date == expected


# --- merge / dedup -----------------------------------------------------------


def test_merge_idempotent(tmp_path: Path) -> None:
    rows = income_to_rows(
        [_income(period_end=date(2024, 3, 31), accepted=datetime(2024, 5, 2, tzinfo=UTC))],
        endpoint=FundamentalsEndpoint.INCOME_QUARTER,
        fetched_at=datetime(2024, 6, 1, tzinfo=UTC),
    )
    f1 = income_rows_to_frame(rows)
    write(tmp_path, FundamentalsEndpoint.INCOME_QUARTER, "AAPL", f1)
    # Resync identical fetch with a later fetched_at.
    rows2 = income_to_rows(
        [_income(period_end=date(2024, 3, 31), accepted=datetime(2024, 5, 2, tzinfo=UTC))],
        endpoint=FundamentalsEndpoint.INCOME_QUARTER,
        fetched_at=datetime(2024, 7, 1, tzinfo=UTC),
    )
    _, n_total, n_added = sync_endpoint_frame(
        tmp_path,
        FundamentalsEndpoint.INCOME_QUARTER,
        "AAPL",
        income_rows_to_frame(rows2),
    )
    assert n_total == 1
    assert n_added == 0


def test_merge_restatement_preserves_both_rows(tmp_path: Path) -> None:
    """Original Q1 2024 row accepted 2024-05-02; a later restatement with
    accepted_date 2024-08-15 must NOT overwrite the original \u2014 both rows
    must persist so backtest can pick the one available at any bar_date.
    """
    original = income_to_rows(
        [
            _income(
                period_end=date(2024, 3, 31),
                accepted=datetime(2024, 5, 2, tzinfo=UTC),
                eps=1.20,
            )
        ],
        endpoint=FundamentalsEndpoint.INCOME_QUARTER,
        fetched_at=datetime(2024, 6, 1, tzinfo=UTC),
    )
    write(
        tmp_path,
        FundamentalsEndpoint.INCOME_QUARTER,
        "AAPL",
        income_rows_to_frame(original),
    )

    restated = income_to_rows(
        [
            _income(
                period_end=date(2024, 3, 31),
                accepted=datetime(2024, 8, 15, tzinfo=UTC),
                eps=1.05,  # restated lower
            )
        ],
        endpoint=FundamentalsEndpoint.INCOME_QUARTER,
        fetched_at=datetime(2024, 9, 1, tzinfo=UTC),
    )
    _, n_total, n_added = sync_endpoint_frame(
        tmp_path,
        FundamentalsEndpoint.INCOME_QUARTER,
        "AAPL",
        income_rows_to_frame(restated),
    )
    assert n_added == 1
    assert n_total == 2

    loaded = load(tmp_path, FundamentalsEndpoint.INCOME_QUARTER, "AAPL")
    eps_by_accepted = dict(
        zip(
            loaded["accepted_date"].dt.date().to_list(),
            loaded["eps"].to_list(),
            strict=True,
        )
    )
    assert eps_by_accepted[date(2024, 5, 2)] == pytest.approx(1.20)
    assert eps_by_accepted[date(2024, 8, 15)] == pytest.approx(1.05)


def test_merge_keeps_latest_fetched_for_same_dedup_key(tmp_path: Path) -> None:
    """If two rows have the same dedup key but one was fetched later (e.g.
    we re-fetched and FMP filled in additional fields), the later fetch wins.
    """
    earlier = income_to_rows(
        [_income(period_end=date(2024, 3, 31), accepted=datetime(2024, 5, 2, tzinfo=UTC), eps=1.0)],
        endpoint=FundamentalsEndpoint.INCOME_QUARTER,
        fetched_at=datetime(2024, 6, 1, tzinfo=UTC),
    )
    later = income_to_rows(
        [
            _income(
                period_end=date(2024, 3, 31),
                accepted=datetime(2024, 5, 2, tzinfo=UTC),
                eps=1.05,
            )
        ],
        endpoint=FundamentalsEndpoint.INCOME_QUARTER,
        fetched_at=datetime(2024, 9, 1, tzinfo=UTC),
    )
    merged = merge(income_rows_to_frame(earlier), income_rows_to_frame(later))
    assert merged.height == 1
    assert merged["eps"].to_list() == [1.05]
    assert merged["fetched_at"].dt.date().to_list() == [date(2024, 9, 1)]


def test_merge_empty_existing_or_new(tmp_path: Path) -> None:
    rows = income_to_rows(
        [_income(period_end=date(2024, 3, 31), accepted=datetime(2024, 5, 2, tzinfo=UTC))],
        endpoint=FundamentalsEndpoint.INCOME_QUARTER,
        fetched_at=datetime(2024, 6, 1, tzinfo=UTC),
    )
    f = income_rows_to_frame(rows)
    empty = pl.DataFrame(schema=INCOME_COLUMNS)
    assert merge(empty, f).height == 1
    assert merge(f, empty).height == 1


# --- load() memoization ------------------------------------------------------


def test_load_caches_repeated_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two successive load() calls for the same key must hit parquet exactly once."""
    rows = income_to_rows(
        [_income(period_end=date(2024, 3, 31), accepted=datetime(2024, 5, 2, tzinfo=UTC))],
        endpoint=FundamentalsEndpoint.INCOME_QUARTER,
        fetched_at=datetime(2024, 6, 1, tzinfo=UTC),
    )
    write(
        tmp_path,
        FundamentalsEndpoint.INCOME_QUARTER,
        "AAPL",
        income_rows_to_frame(rows),
    )

    call_count = {"n": 0}
    real_read = pl.read_parquet

    def spy(path: Any, *args: Any, **kwargs: Any) -> pl.DataFrame:
        call_count["n"] += 1
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr("canslim.data.fundamentals_cache.pl.read_parquet", spy)

    first = load(tmp_path, FundamentalsEndpoint.INCOME_QUARTER, "AAPL")
    second = load(tmp_path, FundamentalsEndpoint.INCOME_QUARTER, "AAPL")

    assert call_count["n"] == 1
    assert first.height == 1
    assert second.height == 1
    # Cached frames are the same object.
    assert first is second


def test_write_invalidates_cache(tmp_path: Path) -> None:
    """write() must drop the cached frame so the next load() sees fresh data."""
    first_rows = income_to_rows(
        [
            _income(
                period_end=date(2024, 3, 31),
                accepted=datetime(2024, 5, 2, tzinfo=UTC),
                eps=1.0,
            )
        ],
        endpoint=FundamentalsEndpoint.INCOME_QUARTER,
        fetched_at=datetime(2024, 6, 1, tzinfo=UTC),
    )
    write(
        tmp_path,
        FundamentalsEndpoint.INCOME_QUARTER,
        "AAPL",
        income_rows_to_frame(first_rows),
    )
    initial = load(tmp_path, FundamentalsEndpoint.INCOME_QUARTER, "AAPL")
    assert initial["eps"].to_list() == [1.0]

    updated_rows = income_to_rows(
        [
            _income(
                period_end=date(2024, 3, 31),
                accepted=datetime(2024, 5, 2, tzinfo=UTC),
                eps=2.5,
            )
        ],
        endpoint=FundamentalsEndpoint.INCOME_QUARTER,
        fetched_at=datetime(2024, 7, 1, tzinfo=UTC),
    )
    write(
        tmp_path,
        FundamentalsEndpoint.INCOME_QUARTER,
        "AAPL",
        income_rows_to_frame(updated_rows),
    )
    refreshed = load(tmp_path, FundamentalsEndpoint.INCOME_QUARTER, "AAPL")
    assert refreshed["eps"].to_list() == [2.5]


def test_clear_load_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After clear_load_cache() the next load() must hit disk again."""
    rows = income_to_rows(
        [_income(period_end=date(2024, 3, 31), accepted=datetime(2024, 5, 2, tzinfo=UTC))],
        endpoint=FundamentalsEndpoint.INCOME_QUARTER,
        fetched_at=datetime(2024, 6, 1, tzinfo=UTC),
    )
    write(
        tmp_path,
        FundamentalsEndpoint.INCOME_QUARTER,
        "AAPL",
        income_rows_to_frame(rows),
    )

    call_count = {"n": 0}
    real_read = pl.read_parquet

    def spy(path: Any, *args: Any, **kwargs: Any) -> pl.DataFrame:
        call_count["n"] += 1
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr("canslim.data.fundamentals_cache.pl.read_parquet", spy)

    load(tmp_path, FundamentalsEndpoint.INCOME_QUARTER, "AAPL")
    load(tmp_path, FundamentalsEndpoint.INCOME_QUARTER, "AAPL")
    assert call_count["n"] == 1

    clear_load_cache()
    load(tmp_path, FundamentalsEndpoint.INCOME_QUARTER, "AAPL")
    assert call_count["n"] == 2
