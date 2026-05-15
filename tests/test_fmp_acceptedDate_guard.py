# ruff: noqa: N999
"""Tests for the FMP acceptedDate guard + pit_estimated migration (PR26).

Module name matches the brief on issue #26 (`test_fmp_acceptedDate_guard.py`);
the camelCase in `acceptedDate` is preserved as a domain term.

Two defects, one PR:

  1. `_parse_income` (and `_parse_key_metric`) must reject non-credible
     `acceptedDate` values shipped by FMP for delisted / foreign symbols.
     The row keeps its financial data; only the PIT anchor is voided
     (`accepted_date=None`) so the cache `_pit_anchor` falls back to
     `period_end + 45 days` with `pit_estimated=True`.
  2. Cache migration script flips `pit_estimated` False -> True on rows
     where the value-correct fallback was already written.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from scripts.migrate_pit_estimated_flag import migrate_file

from canslim.data.fmp_client import (
    KeyMetric,
    _accepted_date_or_none,
    _parse_income,
    _parse_key_metric,
)
from canslim.data.fundamentals_cache import (
    KEY_METRICS_COLUMNS,
    FundamentalsEndpoint,
    _pit_anchor,
    metrics_rows_to_frame,
    metrics_to_rows,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _income_row(
    *,
    period_end: str = "2024-12-31",
    accepted_date: str | None = "2025-02-15 16:30:00",
    omit_accepted: bool = False,
) -> dict[str, object]:
    """Build a minimal FMP income-statement JSON row for testing.

    `omit_accepted=True` drops the `acceptedDate` key entirely (the
    `not in row` case the legacy filter caught). `accepted_date=None`
    sends an explicit JSON null.
    """
    row: dict[str, object] = {
        "symbol": "TEST",
        "date": period_end,
        "period": "FY",
        "calendarYear": "2024",
        "fiscalYear": "2024",
        "eps": 1.50,
        "epsdiluted": 1.45,
        "revenue": 1000.0,
        "netIncome": 100.0,
    }
    if not omit_accepted:
        row["acceptedDate"] = accepted_date
    return row


# ---------------------------------------------------------------------------
# Defect 1 — _parse_income guard
# ---------------------------------------------------------------------------


def test_parse_income_drops_missing_acceptedDate() -> None:  # noqa: N802
    """`acceptedDate` key absent -> accepted_date=None on the parsed row."""
    stmt = _parse_income(_income_row(omit_accepted=True))
    assert stmt is not None
    assert stmt.accepted_date is None
    # Financial fields are preserved.
    assert stmt.eps == 1.50


def test_parse_income_drops_null_acceptedDate() -> None:  # noqa: N802
    """JSON `null` -> accepted_date=None."""
    stmt = _parse_income(_income_row(accepted_date=None))
    assert stmt is not None
    assert stmt.accepted_date is None


def test_parse_income_drops_empty_acceptedDate() -> None:  # noqa: N802
    """Empty string -> accepted_date=None."""
    stmt = _parse_income(_income_row(accepted_date=""))
    assert stmt is not None
    assert stmt.accepted_date is None


def test_parse_income_drops_acceptedDate_equals_period() -> None:  # noqa: N802
    """`acceptedDate = 2024-12-31 00:00:00` for `date = 2024-12-31`
    (the FMP midnight-NY pattern on delisted / foreign symbols)
    must NOT be trusted as a PIT anchor."""
    stmt = _parse_income(_income_row(period_end="2024-12-31", accepted_date="2024-12-31 00:00:00"))
    assert stmt is not None
    assert stmt.accepted_date is None


def test_parse_income_drops_acceptedDate_before_period() -> None:  # noqa: N802
    """`acceptedDate` strictly before `date` is physically impossible."""
    stmt = _parse_income(_income_row(period_end="2024-12-31", accepted_date="2024-12-30 19:00:00"))
    assert stmt is not None
    assert stmt.accepted_date is None


def test_parse_income_accepts_normal_acceptedDate() -> None:  # noqa: N802
    """Real-looking filing: 6 weeks after FY end."""
    stmt = _parse_income(_income_row(period_end="2024-12-31", accepted_date="2025-02-15 16:30:00"))
    assert stmt is not None
    assert stmt.accepted_date == datetime(2025, 2, 15, 16, 30, tzinfo=UTC)


def test_parse_income_accepts_one_day_after_period() -> None:
    """Boundary: `accepted = period_end + 1 day` is the earliest credible filing."""
    stmt = _parse_income(_income_row(period_end="2024-12-31", accepted_date="2025-01-01 09:00:00"))
    assert stmt is not None
    assert stmt.accepted_date == datetime(2025, 1, 1, 9, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Defect 2 — pit_estimated wiring + key_metrics same guard
# ---------------------------------------------------------------------------


def test_pit_anchor_none_sets_estimated_true() -> None:
    """Direct invariant: `_pit_anchor(None, period_end)` returns +45d, True."""
    period_end = date(2024, 12, 31)
    ts, flag = _pit_anchor(None, period_end)
    assert flag is True
    expected = datetime.combine(period_end, datetime.min.time(), tzinfo=UTC) + timedelta(days=45)
    assert ts == expected


def test_key_metric_with_none_accepted_writes_estimated_true_to_parquet(
    tmp_path: Path,
) -> None:
    """End-to-end: KeyMetric(accepted_date=None) -> parquet -> pit_estimated=True."""
    km = KeyMetric(
        symbol="TEST",
        period_end=date(2024, 12, 31),
        period="FY",
        roe=0.18,
        accepted_date=None,
    )
    rows = metrics_to_rows(
        [km],
        endpoint=FundamentalsEndpoint.KEY_METRICS_ANNUAL,
        fetched_at=datetime(2025, 6, 1, tzinfo=UTC),
    )
    frame = metrics_rows_to_frame(rows)
    parquet_path = tmp_path / "TEST.parquet"
    frame.write_parquet(parquet_path)
    # Round-trip through parquet so we catch any boolean coercion on the way out.
    back = pl.read_parquet(parquet_path)
    assert back.height == 1
    pit_value = back["pit_estimated"].to_list()[0]
    assert pit_value is True
    expected_accepted = datetime.combine(
        date(2024, 12, 31), datetime.min.time(), tzinfo=UTC
    ) + timedelta(days=45)
    assert back["accepted_date"].to_list()[0] == expected_accepted


def test_parse_key_metric_applies_same_guard() -> None:
    """`_parse_key_metric` shares the FMP-midnight guard with `_parse_income`.

    Defensive: today FMP usually omits acceptedDate on key-metrics, but if it
    ever starts shipping the same bogus midnight value we want the same
    behaviour (route through the fallback).
    """
    km = _parse_key_metric(
        {
            "symbol": "TEST",
            "date": "2024-12-31",
            "period": "FY",
            "acceptedDate": "2024-12-31 00:00:00",
            "roe": 0.18,
        }
    )
    assert km.accepted_date is None


# ---------------------------------------------------------------------------
# Migration script
# ---------------------------------------------------------------------------


def _write_parquet(
    path: Path,
    *,
    period_end: date,
    accepted_date: datetime,
    pit_estimated: bool,
) -> None:
    """Build a single-row key-metrics parquet using the canonical schema."""
    frame = pl.DataFrame(
        {
            "symbol": ["TEST"],
            "period_end": [period_end],
            "period_type": ["A"],
            "accepted_date": [accepted_date],
            "pit_estimated": [pit_estimated],
            "source_endpoint": [FundamentalsEndpoint.KEY_METRICS_ANNUAL.value],
            "fetched_at": [datetime(2025, 6, 1, tzinfo=UTC)],
            "period_label": ["FY"],
            "roe": [0.18],
            "debt_to_equity": [None],
            "current_ratio": [None],
            "gross_profit_margin": [None],
            "operating_profit_margin": [None],
            "net_profit_margin": [None],
            "return_on_assets": [None],
        },
        schema=KEY_METRICS_COLUMNS,
    )
    frame.write_parquet(path)


def test_migrate_script_flips_existing_false_rows(tmp_path: Path) -> None:
    """Row at exact +45d fallback with pit_estimated=False -> migration flips it."""
    period_end = date(2024, 12, 31)
    fallback_ts = datetime.combine(period_end, datetime.min.time(), tzinfo=UTC) + timedelta(days=45)
    parquet = tmp_path / "TEST.parquet"
    _write_parquet(
        parquet,
        period_end=period_end,
        accepted_date=fallback_ts,
        pit_estimated=False,
    )
    flipped = migrate_file(parquet)
    assert flipped == 1
    back = pl.read_parquet(parquet)
    assert back["pit_estimated"].to_list()[0] is True


def test_migrate_script_idempotent(tmp_path: Path) -> None:
    """Second run on an already-fixed parquet is a no-op."""
    period_end = date(2024, 12, 31)
    fallback_ts = datetime.combine(period_end, datetime.min.time(), tzinfo=UTC) + timedelta(days=45)
    parquet = tmp_path / "TEST.parquet"
    _write_parquet(
        parquet,
        period_end=period_end,
        accepted_date=fallback_ts,
        pit_estimated=False,
    )
    first = migrate_file(parquet)
    second = migrate_file(parquet)
    assert first == 1
    assert second == 0


def test_migrate_script_leaves_real_filings_alone(tmp_path: Path) -> None:
    """A real filing at +30d MUST NOT be flipped, even with pit_estimated=False
    (which would be a separate data integrity issue we are NOT fixing here)."""
    period_end = date(2024, 12, 31)
    real_filing = datetime.combine(period_end, datetime.min.time(), tzinfo=UTC) + timedelta(days=30)
    parquet = tmp_path / "TEST.parquet"
    _write_parquet(
        parquet,
        period_end=period_end,
        accepted_date=real_filing,
        pit_estimated=False,
    )
    flipped = migrate_file(parquet)
    assert flipped == 0
    back = pl.read_parquet(parquet)
    # Untouched.
    assert back["pit_estimated"].to_list()[0] is False
    assert back["accepted_date"].to_list()[0] == real_filing


# ---------------------------------------------------------------------------
# Sanity: the new shared guard function
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected_none",
    [
        (None, True),
        ("", True),
        ("   ", True),
        ("2024-12-31 00:00:00", True),  # equals period_end
        ("2024-12-30 23:59:59", True),  # strictly before period_end
        ("not-a-date", True),  # unparseable -> safe None
        ("2025-02-15 16:30:00", False),  # genuine filing
    ],
)
def test_accepted_date_or_none_truth_table(raw: str | None, expected_none: bool) -> None:
    period_end = date(2024, 12, 31)
    result = _accepted_date_or_none(raw, period_end)
    if expected_none:
        assert result is None
    else:
        assert result is not None
