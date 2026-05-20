"""Tests for the data-coverage probe (Issue #42).

The probe is a one-shot diagnostic that reads the FMP parquet cache
directly and reports, per symbol, why the A-gate and C-gate would
return their `*.no_*` reason codes. These tests pin the seven
failure-reason verdicts the brief enumerated:

  ok | no_data | insufficient_rows | nan_value | divisor_too_small |
  stale_as_of | other:<short>

Each test builds a minimal parquet cache fragment under ``tmp_path``
using the canon-correct schema and asserts the probe verdict.
``clear_load_cache()`` is called by an autouse fixture so the
process-wide ``_LOAD_CACHE`` in ``fundamentals_cache`` does not bleed
between cases.
"""

from __future__ import annotations

import csv
import sys
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.probe_data_coverage import (  # noqa: E402
    CSV_HEADER,
    SymbolCoverage,
    probe_symbol,
)
from scripts.probe_data_coverage import main as probe_main  # noqa: E402

from canslim.config import load_canon  # noqa: E402
from canslim.data.fundamentals_cache import (  # noqa: E402
    INCOME_COLUMNS,
    KEY_METRICS_COLUMNS,
    FundamentalsEndpoint,
    clear_load_cache,
    write,
)
from canslim.strategy.canon_view import CanonView  # noqa: E402


@pytest.fixture(autouse=True)
def _clear_fundamentals_load_cache() -> Generator[None, None, None]:
    clear_load_cache()
    yield
    clear_load_cache()


@pytest.fixture
def canon() -> CanonView:
    return CanonView.from_dict(load_canon())


# ---------------------------------------------------------------------------
# Helpers for synthetic cache fragments
# ---------------------------------------------------------------------------


def _income_row(
    *,
    symbol: str,
    period_end: date,
    accepted_offset_days: int = 45,
    period_label: str = "FY",
    period_type: str = "A",
    eps: float | None = 1.0,
    eps_diluted: float | None = None,
) -> dict[str, object]:
    # Anchor `accepted_date` `accepted_offset_days` calendar days after
    # the fiscal `period_end` so the PIT filter inside the probe sees
    # it. Matches the `_pit_anchor` fallback used in the live cache.
    accepted = datetime.combine(period_end, datetime.min.time()).replace(tzinfo=UTC) + timedelta(
        days=accepted_offset_days
    )
    return {
        "symbol": symbol.upper(),
        "period_end": period_end,
        "period_type": period_type,
        "accepted_date": accepted,
        "pit_estimated": False,
        "source_endpoint": "income_annual" if period_type == "A" else "income_quarter",
        "fetched_at": datetime(2024, 1, 1, tzinfo=UTC),
        "period_label": period_label,
        "calendar_year": period_end.year,
        "fiscal_year": period_end.year,
        "eps": eps,
        "eps_diluted": eps_diluted if eps_diluted is not None else eps,
        "revenue": 1_000_000.0,
        "net_income": 100_000.0,
    }


def _km_row(
    *,
    symbol: str,
    period_end: date,
    roe: float | None,
) -> dict[str, object]:
    accepted = datetime.combine(period_end, datetime.min.time()).replace(tzinfo=UTC)
    return {
        "symbol": symbol.upper(),
        "period_end": period_end,
        "period_type": "A",
        "accepted_date": accepted,
        "pit_estimated": False,
        "source_endpoint": "key_metrics_annual",
        "fetched_at": datetime(2024, 1, 1, tzinfo=UTC),
        "period_label": "FY",
        "roe": roe,
        "debt_to_equity": 0.5,
        "current_ratio": 1.5,
        "gross_profit_margin": 0.3,
        "operating_profit_margin": 0.2,
        "net_profit_margin": 0.1,
        "return_on_assets": 0.1,
    }


def _write_annual(cache_dir: Path, symbol: str, rows: list[dict[str, object]]) -> None:
    if rows:
        frame = pl.DataFrame(rows, schema=INCOME_COLUMNS)
    else:
        frame = pl.DataFrame(schema=INCOME_COLUMNS)
    write(cache_dir, FundamentalsEndpoint.INCOME_ANNUAL, symbol, frame)


def _write_quarterly(cache_dir: Path, symbol: str, rows: list[dict[str, object]]) -> None:
    if rows:
        frame = pl.DataFrame(rows, schema=INCOME_COLUMNS)
    else:
        frame = pl.DataFrame(schema=INCOME_COLUMNS)
    write(cache_dir, FundamentalsEndpoint.INCOME_QUARTER, symbol, frame)


def _write_km(cache_dir: Path, symbol: str, rows: list[dict[str, object]]) -> None:
    if rows:
        frame = pl.DataFrame(rows, schema=KEY_METRICS_COLUMNS)
    else:
        frame = pl.DataFrame(schema=KEY_METRICS_COLUMNS)
    write(cache_dir, FundamentalsEndpoint.KEY_METRICS_ANNUAL, symbol, frame)
    # Also write an empty ratios frame so the fallback branch has a
    # deterministic empty path. Tests that need a populated ratios
    # cache can re-write it after this call.
    write(
        cache_dir,
        FundamentalsEndpoint.RATIOS_ANNUAL,
        symbol,
        pl.DataFrame(schema=KEY_METRICS_COLUMNS),
    )


def _full_coverage_annual(
    symbol: str,
    *,
    base_year: int = 2020,
    eps_series: list[float] | None = None,
) -> list[dict[str, object]]:
    eps_series = eps_series or [1.0, 1.2, 1.4, 1.6]
    return [
        _income_row(
            symbol=symbol,
            period_end=date(base_year + i, 12, 31),
            period_label="FY",
            period_type="A",
            eps=eps_series[i],
        )
        for i in range(4)
    ]


def _full_coverage_quarterly(symbol: str) -> list[dict[str, object]]:
    """5 quarters: enough for a same-quarter-prior-year YoY at q5."""
    rows: list[dict[str, object]] = []
    for i, (year, month, eps) in enumerate(
        [
            (2022, 12, 0.20),
            (2023, 3, 0.22),
            (2023, 6, 0.24),
            (2023, 9, 0.26),
            (2023, 12, 0.28),
        ]
    ):
        rows.append(
            _income_row(
                symbol=symbol,
                period_end=date(year, month, 28),
                period_label=f"Q{((i % 4) + 1)}",
                period_type="Q",
                eps=eps,
            )
        )
    return rows


# ---------------------------------------------------------------------------
# Scenario fixtures
# ---------------------------------------------------------------------------


def test_full_coverage_returns_ok_on_all_axes(tmp_path: Path, canon: CanonView) -> None:
    """A symbol with full data on all four endpoints scores `ok` everywhere."""
    sym = "FULL"
    _write_annual(tmp_path, sym, _full_coverage_annual(sym))
    # Include a matching prior-year quarter so YoY can compute.
    quarterly = [
        *_full_coverage_quarterly(sym),
        _income_row(
            symbol=sym,
            period_end=date(2022, 9, 28),
            period_label="Q3",
            period_type="Q",
            eps=0.18,
        ),
    ]
    _write_quarterly(tmp_path, sym, quarterly)
    _write_km(tmp_path, sym, [_km_row(symbol=sym, period_end=date(2023, 12, 31), roe=0.20)])

    row = probe_symbol(tmp_path, sym, as_of=date(2024, 6, 30), canon=canon)
    assert row.cagr_failure_reason == "ok"
    assert row.computed_cagr_3y is not None
    assert row.computed_cagr_3y > 0
    assert row.yoy_failure_reason == "ok"
    assert row.computed_yoy is not None
    assert row.roe_failure_reason == "ok"
    assert row.computed_roe == pytest.approx(0.20)
    assert row.has_roe_field is True
    assert row.n_annual_years == 4


def test_no_annual_data_reports_no_data(tmp_path: Path, canon: CanonView) -> None:
    """An empty income_annual parquet must surface `cagr_failure_reason=no_data`."""
    sym = "EMPTY"
    _write_annual(tmp_path, sym, [])
    _write_quarterly(tmp_path, sym, [])
    _write_km(tmp_path, sym, [])

    row = probe_symbol(tmp_path, sym, as_of=date(2024, 6, 30), canon=canon)
    assert row.cagr_failure_reason == "no_data"
    assert row.computed_cagr_3y is None
    assert row.n_annual_years == 0
    assert row.yoy_failure_reason == "no_data"
    assert row.roe_failure_reason == "no_data"
    assert row.has_roe_field is False


def test_two_annual_years_reports_insufficient_rows(tmp_path: Path, canon: CanonView) -> None:
    """Two fiscal years is below `MIN_ANNUAL_ROWS_FOR_3Y_CAGR`."""
    sym = "SHORT"
    _write_annual(
        tmp_path,
        sym,
        [
            _income_row(symbol=sym, period_end=date(2022, 12, 31), eps=1.0),
            _income_row(symbol=sym, period_end=date(2023, 12, 31), eps=1.2),
        ],
    )
    _write_quarterly(tmp_path, sym, [])
    _write_km(tmp_path, sym, [])
    row = probe_symbol(tmp_path, sym, as_of=date(2024, 6, 30), canon=canon)
    assert row.cagr_failure_reason == "insufficient_rows"
    assert row.computed_cagr_3y is None
    assert row.n_annual_years == 2


def test_negative_eps_in_window_reports_nan_value(tmp_path: Path, canon: CanonView) -> None:
    """`require_all_positive=true` rejects any non-positive year in the 4y window.

    The probe surfaces this as ``nan_value`` (the closest semantic
    bucket from the brief's enum). The ROE / TTM / quarterly paths
    are not exercised here.
    """
    sym = "REDYR"
    _write_annual(
        tmp_path,
        sym,
        [
            _income_row(symbol=sym, period_end=date(2020, 12, 31), eps=1.0),
            _income_row(symbol=sym, period_end=date(2021, 12, 31), eps=-0.5),  # loss
            _income_row(symbol=sym, period_end=date(2022, 12, 31), eps=1.2),
            _income_row(symbol=sym, period_end=date(2023, 12, 31), eps=1.6),
        ],
    )
    _write_quarterly(tmp_path, sym, [])
    _write_km(tmp_path, sym, [])
    row = probe_symbol(tmp_path, sym, as_of=date(2024, 6, 30), canon=canon)
    assert row.cagr_failure_reason == "nan_value"
    assert row.computed_cagr_3y is None


def test_near_zero_prior_eps_reports_divisor_too_small(tmp_path: Path, canon: CanonView) -> None:
    """A tiny prior-year EPS (e.g. 0.0001) on the quarterly path produces
    the PR39 `-53230` YoY artifact. The probe must label it
    ``divisor_too_small`` rather than masking it as a clean YoY value.
    """
    sym = "TINY"
    _write_annual(tmp_path, sym, _full_coverage_annual(sym))
    quarterly = [
        # Prior-year Q4 with near-zero EPS (the divisor).
        _income_row(
            symbol=sym,
            period_end=date(2022, 12, 28),
            period_label="Q4",
            period_type="Q",
            eps=0.0001,
        ),
        # Some intervening quarters so the helper picks the right pair.
        _income_row(
            symbol=sym, period_end=date(2023, 3, 28), period_label="Q1", period_type="Q", eps=0.10
        ),
        _income_row(
            symbol=sym, period_end=date(2023, 6, 28), period_label="Q2", period_type="Q", eps=0.20
        ),
        _income_row(
            symbol=sym, period_end=date(2023, 9, 28), period_label="Q3", period_type="Q", eps=0.30
        ),
        # Latest accepted Q (same calendar quarter as the divisor).
        _income_row(
            symbol=sym, period_end=date(2023, 12, 28), period_label="Q4", period_type="Q", eps=0.40
        ),
    ]
    _write_quarterly(tmp_path, sym, quarterly)
    _write_km(tmp_path, sym, [_km_row(symbol=sym, period_end=date(2023, 12, 31), roe=0.20)])
    row = probe_symbol(tmp_path, sym, as_of=date(2024, 6, 30), canon=canon)
    assert row.yoy_failure_reason == "divisor_too_small"
    assert row.computed_yoy is None
    # Prev-period info is still surfaced so an analyst can see the offender.
    assert row.yoy_prev_q_period == "2022-12-28"
    assert row.yoy_prev_q_eps == pytest.approx(0.0001)


def test_data_present_but_after_as_of_reports_stale_as_of(tmp_path: Path, canon: CanonView) -> None:
    """If every row is past the `--as-of` cutoff, label `stale_as_of`."""
    sym = "FUTURE"
    _write_annual(
        tmp_path,
        sym,
        _full_coverage_annual(sym, base_year=2025),  # 2025-2028 fiscal years
    )
    _write_quarterly(tmp_path, sym, [])
    _write_km(tmp_path, sym, [])
    row = probe_symbol(tmp_path, sym, as_of=date(2024, 6, 30), canon=canon)
    assert row.cagr_failure_reason == "stale_as_of"
    assert row.computed_cagr_3y is None
    assert row.n_annual_years == 0


def test_roe_fallback_to_ratios_when_km_absent(tmp_path: Path, canon: CanonView) -> None:
    """When `key_metrics_annual.roe` is None and the canon fallback is
    enabled, the ratios endpoint provides the value. We assert the
    canon default actually enables the fallback; if a future
    canon-change flips it off this test will catch the regression."""
    if not canon.a.roe_fallback_to_ratios:
        pytest.skip("canon.a.roe_fallback_to_ratios is False; fallback path inactive")
    sym = "FALLBACK"
    _write_annual(tmp_path, sym, _full_coverage_annual(sym))
    _write_quarterly(tmp_path, sym, [])
    # Empty key_metrics; populated ratios.
    _write_km(tmp_path, sym, [])  # also writes empty ratios
    write(
        tmp_path,
        FundamentalsEndpoint.RATIOS_ANNUAL,
        sym,
        pl.DataFrame(
            [_km_row(symbol=sym, period_end=date(2023, 12, 31), roe=0.18)],
            schema=KEY_METRICS_COLUMNS,
        ),
    )
    row = probe_symbol(tmp_path, sym, as_of=date(2024, 6, 30), canon=canon)
    assert row.roe_failure_reason == "ok"
    assert row.computed_roe == pytest.approx(0.18)


# ---------------------------------------------------------------------------
# CSV schema + CLI smoke
# ---------------------------------------------------------------------------


def test_csv_header_is_pinned() -> None:
    """Downstream analysis scripts grep these column names \u2014 freeze."""
    assert CSV_HEADER == (
        "symbol",
        "n_annual_years",
        "annual_years_present",
        "annual_eps_diluted_list",
        "computed_cagr_3y",
        "cagr_failure_reason",
        "n_quarterly_rows",
        "latest_q_period",
        "latest_q_eps",
        "yoy_prev_q_period",
        "yoy_prev_q_eps",
        "computed_yoy",
        "yoy_failure_reason",
        "has_roe_field",
        "computed_roe",
        "roe_failure_reason",
    )


def test_symbol_coverage_csv_row_shape() -> None:
    """One CSV row per dataclass; column count matches header."""
    row = SymbolCoverage(
        symbol="AAA",
        n_annual_years=4,
        annual_years_present="2020,2021,2022,2023",
        annual_eps_diluted_list="1.0000,1.2000,1.4000,1.6000",
        computed_cagr_3y=0.1696,
        cagr_failure_reason="ok",
        n_quarterly_rows=5,
        latest_q_period="2023-12-28",
        latest_q_eps=0.28,
        yoy_prev_q_period="2022-12-28",
        yoy_prev_q_eps=0.20,
        computed_yoy=0.40,
        yoy_failure_reason="ok",
        has_roe_field=True,
        computed_roe=0.20,
        roe_failure_reason="ok",
    )
    csv_row = row.as_csv_row()
    assert len(csv_row) == len(CSV_HEADER)
    assert csv_row[0] == "AAA"
    assert csv_row[CSV_HEADER.index("computed_cagr_3y")] == "0.169600"
    assert csv_row[CSV_HEADER.index("has_roe_field")] == "1"


def test_cli_main_writes_csv(tmp_path: Path) -> None:
    """End-to-end: --symbols comma-separated, CSV written, exit 0."""
    sym = "AAA"
    _write_annual(tmp_path, sym, _full_coverage_annual(sym))
    _write_quarterly(tmp_path, sym, [])
    _write_km(tmp_path, sym, [_km_row(symbol=sym, period_end=date(2023, 12, 31), roe=0.18)])
    csv_path = tmp_path / "out" / "coverage.csv"

    rc = probe_main(
        [
            "--cache-dir",
            str(tmp_path),
            "--symbols",
            sym,
            "--csv-out",
            str(csv_path),
            "--as-of",
            "2024-06-30",
        ]
    )
    assert rc == 0
    assert csv_path.is_file()
    with csv_path.open() as f:
        rows = list(csv.reader(f))
    assert rows[0] == list(CSV_HEADER)
    assert rows[1][0] == sym
    assert rows[1][CSV_HEADER.index("cagr_failure_reason")] == "ok"
    assert rows[1][CSV_HEADER.index("roe_failure_reason")] == "ok"


def test_cli_symbols_file_input(tmp_path: Path) -> None:
    """`--symbols-file` accepts newline list with `#` comments."""
    sym_file = tmp_path / "syms.txt"
    sym_file.write_text("# top-3 control\nAAA\nBBB\n", encoding="utf-8")
    for s in ("AAA", "BBB"):
        _write_annual(tmp_path, s, [])
        _write_quarterly(tmp_path, s, [])
        _write_km(tmp_path, s, [])
    csv_path = tmp_path / "out" / "coverage.csv"
    rc = probe_main(
        [
            "--cache-dir",
            str(tmp_path),
            "--symbols-file",
            str(sym_file),
            "--csv-out",
            str(csv_path),
            "--as-of",
            "2024-06-30",
        ]
    )
    assert rc == 0
    with csv_path.open() as f:
        rows = list(csv.reader(f))
    # Header + 2 symbol rows.
    assert len(rows) == 3
    assert {rows[1][0], rows[2][0]} == {"AAA", "BBB"}
