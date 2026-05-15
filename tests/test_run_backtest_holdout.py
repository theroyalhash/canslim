"""Tests for the `--holdout-start` / `--holdout-end` flags.

Full main() integration needs SPY parquet + universe + fundamentals caches
(VPS-only). Here we cover the contract at three layers:

  1. CLI validation (`_validate_holdout`):
     - both flags omitted -> no-op.
     - only one flag set -> ValueError.
     - holdout outside OOS -> ValueError.
     - holdout-start > holdout-end -> ValueError.
  2. Split helper (`_split_oos_into_oos_and_holdout`):
     - equity curve and closed_trades are partitioned by holdout-start.
     - the simulation state (curve continuity) is preserved across the
       boundary: pre.last_equity == hold.first_equity_prior_bar (i.e. the
       split is a slice, not a re-simulation).
  3. Report writer (`_write_report`):
     - holdout section renders with the locked-lid header.
     - OOS window in the metadata reflects the truncated end.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.run_backtest import (  # noqa: E402
    _parse_args,
    _split_oos_into_oos_and_holdout,
    _validate_holdout,
    _write_report,
)

from canslim.backtest.metrics import BacktestMetrics  # noqa: E402
from canslim.strategy.portfolio import ClosedTrade  # noqa: E402


def _common_args(
    *,
    holdout_start: str | None = None,
    holdout_end: str | None = None,
) -> list[str]:
    args = [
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
    ]
    if holdout_start is not None:
        args += ["--holdout-start", holdout_start]
    if holdout_end is not None:
        args += ["--holdout-end", holdout_end]
    return args


def test_no_holdout_args_is_noop() -> None:
    args = _parse_args(_common_args())
    assert args.holdout_start is None
    assert args.holdout_end is None
    # Validation must accept the "neither" case.
    _validate_holdout(args)


def test_only_start_raises() -> None:
    args = _parse_args(_common_args(holdout_start="2026-01-01"))
    with pytest.raises(ValueError, match="must be supplied together"):
        _validate_holdout(args)


def test_only_end_raises() -> None:
    args = _parse_args(_common_args(holdout_end="2026-05-11"))
    with pytest.raises(ValueError, match="must be supplied together"):
        _validate_holdout(args)


def test_holdout_outside_oos_raises() -> None:
    args = _parse_args(_common_args(holdout_start="2022-01-01", holdout_end="2022-12-31"))
    with pytest.raises(ValueError, match="must lie inside OOS"):
        _validate_holdout(args)


def test_holdout_start_after_end_raises() -> None:
    args = _parse_args(_common_args(holdout_start="2026-05-01", holdout_end="2026-01-01"))
    with pytest.raises(ValueError, match="must be <="):
        _validate_holdout(args)


def test_both_valid_passes() -> None:
    args = _parse_args(_common_args(holdout_start="2026-01-01", holdout_end="2026-05-11"))
    _validate_holdout(args)  # no raise


# ---------------------------------------------------------------------------
# Split helper
# ---------------------------------------------------------------------------


@dataclass
class _FakePortfolio:
    closed_trades: list[ClosedTrade] = field(default_factory=list)


def _trade(symbol: str, exit_d: date, return_pct: float) -> ClosedTrade:
    return ClosedTrade(
        symbol=symbol,
        entry_date=date(2023, 6, 1),
        exit_date=exit_d,
        entry_price=100.0,
        exit_price=100.0 * (1.0 + return_pct),
        shares=100,
        pnl_usd=return_pct * 100 * 100,
        return_pct=return_pct,
        exit_reason="e3.partial",
        bars_held=20,
    )


def test_split_partitions_curve_and_trades_by_date() -> None:
    holdout_start = date(2026, 1, 1)
    curve = [
        (date(2025, 12, 29), 110_000.0),
        (date(2025, 12, 30), 111_000.0),  # last pre-holdout bar
        (date(2026, 1, 2), 109_500.0),  # first holdout bar
        (date(2026, 5, 11), 115_000.0),
    ]
    trades = [
        _trade("AAA", date(2025, 11, 15), 0.10),  # pre-holdout
        _trade("BBB", date(2025, 12, 31), -0.05),  # pre-holdout (Dec 31 < Jan 1)
        _trade("CCC", date(2026, 1, 15), 0.20),  # holdout
        _trade("DDD", date(2026, 4, 1), -0.07),  # holdout
    ]
    portfolio = _FakePortfolio(closed_trades=trades)

    oos_metrics, hold_metrics = _split_oos_into_oos_and_holdout(
        equity_curve=curve,
        portfolio=portfolio,
        holdout_start=holdout_start,
    )

    assert oos_metrics.window_label == "OOS"
    assert oos_metrics.n_trades == 2
    assert hold_metrics.window_label == "Holdout"
    assert hold_metrics.n_trades == 2


def test_split_preserves_simulation_continuity() -> None:
    """The pre-side ending equity and the hold-side starting equity must be
    adjacent bars from the SAME continuous run. We do not re-simulate."""
    holdout_start = date(2026, 1, 1)
    curve = [
        (date(2025, 12, 30), 100_000.0),
        (date(2026, 1, 2), 101_500.0),
    ]
    portfolio = _FakePortfolio(closed_trades=[])
    oos_m, hold_m = _split_oos_into_oos_and_holdout(
        equity_curve=curve,
        portfolio=portfolio,
        holdout_start=holdout_start,
    )
    assert oos_m.ending_equity == 100_000.0
    assert hold_m.starting_equity == 101_500.0


# ---------------------------------------------------------------------------
# Report writer
# ---------------------------------------------------------------------------


def _metrics(label: str, calmar: float, n_trades: int) -> BacktestMetrics:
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


def test_report_with_holdout_renders_locked_section(tmp_path: Path) -> None:
    args = _parse_args(_common_args(holdout_start="2026-01-01", holdout_end="2026-05-11"))
    args.report_out = tmp_path / "report.md"
    _write_report(
        args.report_out,
        canon_version="0.1.0",
        is_metrics=_metrics("IS", calmar=1.1, n_trades=200),
        oos_metrics=_metrics("OOS", calmar=1.3, n_trades=60),
        holdout_metrics=_metrics("Holdout", calmar=1.0, n_trades=18),
        is_audit=["is_line"],
        oos_audit=["oos_line"],
        args=args,
        provenance_block="## Run provenance\n\n(stub)\n\n",
    )
    text = args.report_out.read_text(encoding="utf-8")
    # OOS window in metadata reflects the truncated end (holdout-start - 1d).
    assert "- OOS window: 2023-02-01 -> 2025-12-31" in text
    assert "- Holdout window: 2026-01-01 -> 2026-05-11" in text
    # Locked-lid emoji header is present.
    assert "HOLDOUT (do not look at until finalist selected)" in text
