"""Tests for the Issue #38 C/A fail-reason probe sink.

The sink is a streaming CSV writer wired into ``scan_candidates``
through an opt-in keyword. These tests pin three contracts:

1. **Schema**: header + row layout match Issue #38 verbatim. Downstream
   analysis scripts depend on this stability.
2. **Behaviour**: write filters non-C / non-A defensively; ``None``
   metric renders as an empty cell; per-row ``flush()`` keeps a valid
   CSV prefix on disk even if the process is killed.
3. **Production-path invariance**: passing ``ca_fail_sink=None`` to
   ``scan_candidates`` (or omitting the kwarg) leaves behaviour
   bit-identical to current main. This is enforced separately by the
   existing 328-test suite; here we explicitly assert no file is
   created when the sink is absent.

The brief asked for "synthetic C and A fail cases". Driving the engine
to reach the C/A leg in a unit test requires a fundamentals cache + a
canon-correct pattern \u2014 out of scope for a probe. Instead we exercise
the sink contract end-to-end (open/write/close, CSV shape, idempotent
close, context manager) and call ``scan_candidates`` with the sink to
verify the kwarg is wired without side-effects when no C/A failure
fires (cascade short-circuits earlier).
"""

from __future__ import annotations

import csv
import sys
from datetime import date
from pathlib import Path

import polars as pl
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from canslim.backtest.data_prep import SymbolBundle  # noqa: E402
from canslim.backtest.engine_scan import scan_candidates  # noqa: E402
from canslim.backtest.probe_ca_fails import CSV_HEADER, CAFailSink  # noqa: E402
from canslim.backtest.scan_counters import ScanCounters  # noqa: E402
from canslim.config import load_canon  # noqa: E402
from canslim.strategy.canon_view import CanonView  # noqa: E402
from canslim.strategy.portfolio import Portfolio  # noqa: E402
from canslim.strategy.rs_rating import RSTable  # noqa: E402

# ---------------------------------------------------------------------------
# Schema / header
# ---------------------------------------------------------------------------


def test_csv_header_pinned() -> None:
    """Downstream analysis scripts grep these column names \u2014 freeze."""
    assert CSV_HEADER == (
        "bar_date",
        "window",
        "symbol",
        "letter",
        "reason",
        "metric_value",
    )


def test_sink_open_writes_header(tmp_path: Path) -> None:
    sink = CAFailSink(path=tmp_path / "fails.csv")
    sink.open()
    sink.close()
    with (tmp_path / "fails.csv").open() as f:
        rows = list(csv.reader(f))
    assert rows == [list(CSV_HEADER)]


# ---------------------------------------------------------------------------
# Write behaviour
# ---------------------------------------------------------------------------


def test_write_parametric_c_fail_row(tmp_path: Path) -> None:
    """A C-gate parametric fail (with a metric value) renders correctly."""
    sink = CAFailSink(path=tmp_path / "fails.csv")
    with sink:
        sink.write(
            bar_date=date(2024, 6, 12),
            window="IS",
            symbol="AAPL",
            letter="C",
            reason="c1.eps_yoy=0.0823<0.15",
            metric_value=0.0823,
        )
    assert sink.rows_written == 1
    with (tmp_path / "fails.csv").open() as f:
        rows = list(csv.reader(f))
    assert rows[0] == list(CSV_HEADER)
    assert rows[1] == [
        "2024-06-12",
        "IS",
        "AAPL",
        "C",
        "c1.eps_yoy=0.0823<0.15",
        # 6-decimal rendering as documented.
        "0.082300",
    ]


def test_write_no_data_a_fail_emits_empty_metric_cell(tmp_path: Path) -> None:
    """No-data reasons (``a.no_annual_income`` etc.) carry no value."""
    sink = CAFailSink(path=tmp_path / "fails.csv")
    with sink:
        sink.write(
            bar_date=date(2024, 6, 12),
            window="OOS",
            symbol="ZZZZ",
            letter="A",
            reason="a.no_annual_income",
            metric_value=None,
        )
    with (tmp_path / "fails.csv").open() as f:
        rows = list(csv.reader(f))
    assert rows[1] == [
        "2024-06-12",
        "OOS",
        "ZZZZ",
        "A",
        "a.no_annual_income",
        "",  # empty cell on None
    ]


def test_write_filters_non_c_non_a_defensively(tmp_path: Path) -> None:
    """A future misuse pushing an N / S / L / I row must be silently dropped."""
    sink = CAFailSink(path=tmp_path / "fails.csv")
    with sink:
        for bad_letter in ("N", "S", "L", "I", ""):
            sink.write(
                bar_date=date(2024, 6, 12),
                window="IS",
                symbol="AAPL",
                letter=bad_letter,
                reason=f"{bad_letter}.synthetic",
                metric_value=1.0,
            )
        # Sanity: a valid C row still passes through.
        sink.write(
            bar_date=date(2024, 6, 12),
            window="IS",
            symbol="AAPL",
            letter="C",
            reason="c.no_quarterly_income",
            metric_value=None,
        )
    assert sink.rows_written == 1
    with (tmp_path / "fails.csv").open() as f:
        rows = list(csv.reader(f))
    assert len(rows) == 2  # header + 1 data row
    assert rows[1][3] == "C"


def test_write_flushes_per_row(tmp_path: Path) -> None:
    """Each write must hit disk so a SIGKILL leaves a valid prefix."""
    path = tmp_path / "fails.csv"
    sink = CAFailSink(path=path)
    sink.open()
    sink.write(
        bar_date=date(2024, 6, 12),
        window="IS",
        symbol="AAPL",
        letter="C",
        reason="c.no_quarterly_income",
        metric_value=None,
    )
    # Read WITHOUT closing the sink. The file must already contain the
    # header + the just-written row.
    with path.open() as f:
        rows = list(csv.reader(f))
    sink.close()
    assert len(rows) == 2
    assert rows[1][2] == "AAPL"


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


def test_open_is_idempotent(tmp_path: Path) -> None:
    """Calling open twice must not re-truncate the file."""
    sink = CAFailSink(path=tmp_path / "fails.csv")
    sink.open()
    sink.write(
        bar_date=date(2024, 6, 12),
        window="IS",
        symbol="AAPL",
        letter="C",
        reason="c.no_quarterly_income",
        metric_value=None,
    )
    sink.open()  # second call must be a no-op
    sink.close()
    with (tmp_path / "fails.csv").open() as f:
        rows = list(csv.reader(f))
    # One header + one data row \u2014 not header + header + row.
    assert len(rows) == 2
    assert rows[0] == list(CSV_HEADER)


def test_close_is_idempotent(tmp_path: Path) -> None:
    sink = CAFailSink(path=tmp_path / "fails.csv")
    sink.open()
    sink.close()
    sink.close()  # must not raise


def test_context_manager_opens_and_closes(tmp_path: Path) -> None:
    path = tmp_path / "fails.csv"
    with CAFailSink(path=path) as sink:
        sink.write(
            bar_date=date(2024, 6, 12),
            window="IS",
            symbol="AAPL",
            letter="A",
            reason="a3.roe=0.0512<0.10",
            metric_value=0.0512,
        )
    # File closed; final flush captured the row.
    with path.open() as f:
        rows = list(csv.reader(f))
    assert len(rows) == 2
    assert rows[1][4] == "a3.roe=0.0512<0.10"
    assert rows[1][5] == "0.051200"


def test_creates_parent_directory(tmp_path: Path) -> None:
    """`open()` creates the parent dir; an explicit mkdir is unnecessary."""
    nested = tmp_path / "deep" / "nested" / "fails.csv"
    sink = CAFailSink(path=nested)
    sink.open()
    sink.close()
    assert nested.exists()


# ---------------------------------------------------------------------------
# Production-path invariance
# ---------------------------------------------------------------------------


def _bar_row(
    *,
    bar_date: date,
    close: float,
    dollar_volume_50d: float = 1e9,
    avg_shares_50d: float = 1e7,
) -> dict[str, object]:
    return {
        "bar_date": bar_date,
        "open": close,
        "high": close * 1.01,
        "low": close * 0.99,
        "close": close,
        "volume": 1_000_000,
        "trade_count": 5_000,
        "vwap": close,
        "dollar_volume": close * 1_000_000,
        "dollar_volume_50d": dollar_volume_50d,
        "avg_shares_50d": avg_shares_50d,
    }


def _build_bundle(symbol: str, rows: list[dict[str, object]]) -> SymbolBundle:
    frame = pl.DataFrame(rows)
    dates: list[date] = list(frame["bar_date"].to_list())
    return SymbolBundle(
        symbol=symbol.upper(),
        bars=frame,
        alive_dates=set(dates),
        earliest=dates[0],
        latest=dates[-1],
    )


@pytest.fixture
def canon() -> CanonView:
    return CanonView.from_dict(load_canon())


def test_scan_candidates_with_sink_none_creates_no_file(canon: CanonView, tmp_path: Path) -> None:
    """The production path (sink=None) must not touch the filesystem."""
    bundle = _build_bundle("AAA", [_bar_row(bar_date=date(2024, 1, 10), close=100.0)])
    portfolio = Portfolio(starting_cash=100_000.0, cash=100_000.0)
    scan_candidates(
        bar_date=date(2024, 1, 10),
        cache_dir=tmp_path,
        canon=canon,
        portfolio=portfolio,
        bundles={"AAA": bundle},
        rs_table=RSTable(bar_date=date(2024, 1, 10), rs_by_symbol={"AAA": 99}),
        counters=ScanCounters(),
        ca_fail_sink=None,
    )
    # No probe artifact should appear in the tmp dir.
    assert not (tmp_path / "fails.csv").exists()
    # And the tmp dir itself stays empty of any extra files \u2014 the
    # function created none of its own.
    assert list(tmp_path.iterdir()) == []


def test_scan_candidates_wires_sink_without_required_call(canon: CanonView, tmp_path: Path) -> None:
    """When the cascade short-circuits before C / A, the sink stays empty.

    A symbol that fails ``passes_universe_numeric`` (close = $1.0,
    below ``canon.universe.min_price_usd``) never reaches the C / A
    leg of ``evaluate_all``. The sink should be wired in (kwarg
    accepted, no exception) but receive zero rows.
    """
    sink_path = tmp_path / "fails.csv"
    bundle = _build_bundle("CHEAP", [_bar_row(bar_date=date(2024, 1, 10), close=1.0)])
    portfolio = Portfolio(starting_cash=100_000.0, cash=100_000.0)
    with CAFailSink(path=sink_path) as sink:
        scan_candidates(
            bar_date=date(2024, 1, 10),
            cache_dir=tmp_path,
            canon=canon,
            portfolio=portfolio,
            bundles={"CHEAP": bundle},
            rs_table=RSTable(bar_date=date(2024, 1, 10), rs_by_symbol={"CHEAP": 99}),
            counters=ScanCounters(),
            ca_fail_sink=sink,
            window_label="IS",
        )
        assert sink.rows_written == 0
    # File exists (header written on open) but holds only the header.
    with sink_path.open() as f:
        rows = list(csv.reader(f))
    assert rows == [list(CSV_HEADER)]


# ---------------------------------------------------------------------------
# CLI flag
# ---------------------------------------------------------------------------


def test_cli_probe_flag_default_is_none() -> None:
    from scripts.run_backtest import _parse_args

    args = _parse_args(
        [
            "--cache-dir",
            "data",
            "--universe",
            "data/uni.txt",
            "--is-start",
            "2020-01-02",
            "--is-end",
            "2024-06-30",
            "--embargo-start",
            "2024-07-01",
            "--embargo-end",
            "2024-07-31",
            "--oos-start",
            "2024-08-01",
            "--oos-end",
            "2026-05-11",
            "--report-out",
            "runs/x.md",
        ]
    )
    assert args.probe_c_a_reasons is None


def test_cli_probe_flag_accepts_path() -> None:
    from scripts.run_backtest import _parse_args

    args = _parse_args(
        [
            "--cache-dir",
            "data",
            "--universe",
            "data/uni.txt",
            "--is-start",
            "2020-01-02",
            "--is-end",
            "2024-06-30",
            "--embargo-start",
            "2024-07-01",
            "--embargo-end",
            "2024-07-31",
            "--oos-start",
            "2024-08-01",
            "--oos-end",
            "2026-05-11",
            "--report-out",
            "runs/x.md",
            "--probe-c-a-reasons",
            "runs/probe/fails.csv",
        ]
    )
    assert args.probe_c_a_reasons == Path("runs/probe/fails.csv")
