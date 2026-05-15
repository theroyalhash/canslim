"""Tests for the `--skip-is` flag in scripts/run_backtest.

Full main() integration needs SPY parquet + universe + fundamentals caches
(VPS-only). Here we cover the contract at three layers:

  1. argparse: `--skip-is` is opt-in, defaults to False.
  2. report writer: when is_metrics=None, the IS section is replaced by
     a "skipped" marker AND the IS audit block reads "(skipped)".
  3. gate logic: with is_metrics=None, drift and total-trade-count are
     marked skipped and the pass/fail decision only considers OOS.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.run_backtest import (  # noqa: E402
    _gate_status,
    _parse_args,
    _write_report,
)

from canslim.backtest.metrics import BacktestMetrics  # noqa: E402


def _common_args(skip_is: bool = False) -> list[str]:
    return [
        "--cache-dir",
        "data",
        "--universe",
        "data/uni.txt",
        "--is-start",
        "2016-01-04",
        "--is-end",
        "2022-12-31",
        "--embargo-start",
        "2023-01-01",
        "--embargo-end",
        "2023-01-31",
        "--oos-start",
        "2023-02-01",
        "--oos-end",
        "2026-05-11",
        "--report-out",
        "runs/x.md",
    ] + (["--skip-is"] if skip_is else [])


def test_skip_is_defaults_to_false() -> None:
    args = _parse_args(_common_args(skip_is=False))
    assert args.skip_is is False


def test_skip_is_flag_parses_to_true() -> None:
    args = _parse_args(_common_args(skip_is=True))
    assert args.skip_is is True


def _mk_metrics(label: str, calmar: float, n_trades: int) -> BacktestMetrics:
    return BacktestMetrics(
        window_label=label,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 12, 30),
        starting_equity=100_000.0,
        ending_equity=110_000.0,
        cagr=0.10,
        total_return_pct=0.10,
        max_drawdown_pct=-0.05,
        sharpe=1.2,
        calmar=calmar,
        n_trades=n_trades,
        n_wins=int(n_trades * 0.6),
        win_rate=0.6,
        avg_trade_return_pct=0.02,
        avg_winner_pct=0.05,
        avg_loser_pct=-0.03,
    )


def test_gate_with_skip_is_drops_drift_and_total_checks() -> None:
    oos = _mk_metrics("OOS", calmar=1.5, n_trades=60)
    passed, lines = _gate_status(None, oos)
    text = "\n".join(lines)
    assert "Calmar drift = skipped (--skip-is)" in text
    assert "n_trades_total = skipped (--skip-is)" in text
    # Decision: PASS because OOS Calmar >= 1.0 and OOS trades >= 50.
    assert passed is True


def test_gate_with_skip_is_fails_when_oos_below_floor() -> None:
    oos = _mk_metrics("OOS", calmar=0.5, n_trades=60)
    passed, lines = _gate_status(None, oos)
    text = "\n".join(lines)
    assert "Calmar_OOS = 0.500" in text
    assert "FAIL" in text
    assert passed is False


def test_report_renders_is_skipped_marker(tmp_path: Path) -> None:
    args = _parse_args(_common_args(skip_is=True))
    # Re-point --report-out to tmp_path to avoid touching the repo runs/ dir.
    args.report_out = tmp_path / "report.md"

    _write_report(
        args.report_out,
        canon_version="0.1.0",
        is_metrics=None,
        oos_metrics=_mk_metrics("OOS", calmar=1.5, n_trades=60),
        holdout_metrics=None,
        is_audit=None,
        oos_audit=["oos_line_1", "oos_line_2"],
        args=args,
        provenance_block="## Run provenance\n\n(stub)\n\n",
    )
    text = args.report_out.read_text(encoding="utf-8")
    assert "IS window: skipped (--skip-is)" in text
    assert "### IS\n\nskipped (--skip-is)" in text
    # OOS section still present.
    assert "### OOS" in text
    # IS audit block reads "(skipped)" within a fenced code block.
    assert "(skipped)" in text


def test_report_without_skip_is_renders_both_sections(tmp_path: Path) -> None:
    args = _parse_args(_common_args(skip_is=False))
    args.report_out = tmp_path / "report.md"

    _write_report(
        args.report_out,
        canon_version="0.1.0",
        is_metrics=_mk_metrics("IS", calmar=1.2, n_trades=200),
        oos_metrics=_mk_metrics("OOS", calmar=1.4, n_trades=60),
        holdout_metrics=None,
        is_audit=["is_line"],
        oos_audit=["oos_line"],
        args=args,
        provenance_block="## Run provenance\n\n(stub)\n\n",
    )
    text = args.report_out.read_text(encoding="utf-8")
    assert "### IS (" in text  # _format_metrics_table renders "### IS (..)"
    assert "### OOS (" in text
    assert "skipped (--skip-is)" not in text
