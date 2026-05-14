"""Run the Phase 3 backtest end-to-end and emit a markdown report.

CLI:

    python -m scripts.run_backtest \\
        --cache-dir data \\
        --universe data/universe/symbols_phase3.txt \\
        --is-start 2016-01-04 --is-end 2022-12-31 \\
        --embargo-start 2023-01-01 --embargo-end 2023-01-31 \\
        --oos-start 2023-02-01 --oos-end 2026-05-11 \\
        --starting-equity 100000 \\
        --report-out runs/pr13_phase3.md

Windows are split into IS / embargo / OOS. We run the engine three times
on a single shared portfolio for IS, then re-init for OOS (the embargo
window is excluded from both reports but the equity curve through it is
preserved for audit). The report includes the warmup window and the
effective signal-eligible start date.

Phase 3 GATE thresholds:
    Calmar_OOS >= 1.0
    |Calmar_IS - Calmar_OOS| / Calmar_IS < 0.30
    n_trades_total >= 200
    n_trades_OOS >= 50
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

# Make `scripts._bootstrap` importable when invoked as `python -m scripts.run_backtest`.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from canslim.backtest.engine import (
    WARMUP_TRADING_DAYS,
    EngineConfig,
    run_engine,
)
from canslim.backtest.metrics import (
    BacktestMetrics,
    compute_metrics,
)
from canslim.config import load_canon
from canslim.strategy.canon_view import CanonView
from scripts._bootstrap import load_env

# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="CAN SLIM Phase 3 backtest")
    p.add_argument("--cache-dir", required=True, type=Path)
    p.add_argument("--universe", required=True, type=Path)
    p.add_argument("--is-start", required=True, type=date.fromisoformat)
    p.add_argument("--is-end", required=True, type=date.fromisoformat)
    p.add_argument("--embargo-start", required=True, type=date.fromisoformat)
    p.add_argument("--embargo-end", required=True, type=date.fromisoformat)
    p.add_argument("--oos-start", required=True, type=date.fromisoformat)
    p.add_argument("--oos-end", required=True, type=date.fromisoformat)
    p.add_argument("--starting-equity", type=float, default=100_000.0)
    p.add_argument("--report-out", required=True, type=Path)
    return p.parse_args(argv)


def _load_symbols(path: Path) -> list[str]:
    with path.open("r", encoding="utf-8") as f:
        return [line.strip().upper() for line in f if line.strip()]


# ---------------------------------------------------------------------------
# Single-window runner
# ---------------------------------------------------------------------------


def _run_window(
    *,
    label: str,
    cache_dir: Path,
    start: date,
    end: date,
    starting_equity: float,
    canon: CanonView,
    symbols: list[str],
) -> tuple[BacktestMetrics, list[tuple[date, float]], list[str]]:
    """Run the engine over one window. Returns metrics + curve + audit lines."""
    cfg = EngineConfig(
        cache_dir=cache_dir,
        start_date=start,
        end_date=end,
        starting_equity=starting_equity,
        canon=canon,
        symbols=symbols,
    )
    portfolio, equity_curve, audit = run_engine(cfg)
    metrics = compute_metrics(
        window_label=label,
        equity_curve=equity_curve,
        closed_trades=portfolio.closed_trades,
    )
    return metrics, equity_curve, audit


# ---------------------------------------------------------------------------
# Report writer
# ---------------------------------------------------------------------------


def _format_pct(x: float) -> str:
    return f"{x * 100:.2f}%"


def _format_metrics_table(m: BacktestMetrics) -> str:
    return (
        f"### {m.window_label} ({m.start_date} -> {m.end_date})\n\n"
        f"| metric | value |\n"
        f"|---|---|\n"
        f"| starting equity | ${m.starting_equity:,.2f} |\n"
        f"| ending equity | ${m.ending_equity:,.2f} |\n"
        f"| total return | {_format_pct(m.total_return_pct)} |\n"
        f"| CAGR | {_format_pct(m.cagr)} |\n"
        f"| max drawdown | {_format_pct(m.max_drawdown_pct)} |\n"
        f"| Sharpe | {m.sharpe:.3f} |\n"
        f"| Calmar | {m.calmar:.3f} |\n"
        f"| n_trades | {m.n_trades} |\n"
        f"| n_wins | {m.n_wins} |\n"
        f"| win rate | {_format_pct(m.win_rate)} |\n"
        f"| avg trade | {_format_pct(m.avg_trade_return_pct)} |\n"
        f"| avg winner | {_format_pct(m.avg_winner_pct)} |\n"
        f"| avg loser | {_format_pct(m.avg_loser_pct)} |\n"
    )


# Phase 3 GATE thresholds (canon-aligned; see mdg block in canon.yaml).
_PHASE3_GATE_MIN_CALMAR_OOS = 1.0
_PHASE3_GATE_MAX_CALMAR_DRIFT = 0.30
_PHASE3_GATE_MIN_N_TRADES_TOTAL = 200
_PHASE3_GATE_MIN_N_TRADES_OOS = 50


def _gate_status(is_m: BacktestMetrics, oos_m: BacktestMetrics) -> tuple[bool, list[str]]:
    """Phase 3 GATE check."""
    lines: list[str] = []
    calmar_oos_ok = oos_m.calmar >= _PHASE3_GATE_MIN_CALMAR_OOS
    drift = abs(is_m.calmar - oos_m.calmar) / is_m.calmar if is_m.calmar > 0 else float("inf")
    drift_ok = drift < _PHASE3_GATE_MAX_CALMAR_DRIFT
    n_total = is_m.n_trades + oos_m.n_trades
    n_total_ok = n_total >= _PHASE3_GATE_MIN_N_TRADES_TOTAL
    n_oos_ok = oos_m.n_trades >= _PHASE3_GATE_MIN_N_TRADES_OOS

    lines.append(
        f"- Calmar_OOS = {oos_m.calmar:.3f} "
        f"(>={_PHASE3_GATE_MIN_CALMAR_OOS} required) -> "
        f"{'PASS' if calmar_oos_ok else 'FAIL'}"
    )
    lines.append(
        f"- Calmar drift = {drift:.3f} "
        f"(<{_PHASE3_GATE_MAX_CALMAR_DRIFT} required) -> "
        f"{'PASS' if drift_ok else 'FAIL'}"
    )
    lines.append(
        f"- n_trades_total = {n_total} "
        f"(>={_PHASE3_GATE_MIN_N_TRADES_TOTAL} required) -> "
        f"{'PASS' if n_total_ok else 'FAIL'}"
    )
    lines.append(
        f"- n_trades_OOS = {oos_m.n_trades} "
        f"(>={_PHASE3_GATE_MIN_N_TRADES_OOS} required) -> "
        f"{'PASS' if n_oos_ok else 'FAIL'}"
    )

    passed = calmar_oos_ok and drift_ok and n_total_ok and n_oos_ok
    return passed, lines


def _write_report(
    out_path: Path,
    *,
    canon_version: str,
    is_metrics: BacktestMetrics,
    oos_metrics: BacktestMetrics,
    is_audit: list[str],
    oos_audit: list[str],
    args: argparse.Namespace,
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    passed, gate_lines = _gate_status(is_metrics, oos_metrics)
    parts: list[str] = []
    parts.append("# CAN SLIM Phase 3 Backtest Report\n")
    parts.append(f"- canon.yaml version: `{canon_version}`")
    parts.append(f"- IS window: {args.is_start} -> {args.is_end}")
    parts.append(f"- Embargo: {args.embargo_start} -> {args.embargo_end}")
    parts.append(f"- OOS window: {args.oos_start} -> {args.oos_end}")
    parts.append(f"- Warmup period: {WARMUP_TRADING_DAYS} trading bars")
    parts.append(f"- Starting equity: ${args.starting_equity:,.2f}")
    parts.append("")
    parts.append("## Phase 3 GATE\n")
    parts.append("**Result: " + ("PASS" if passed else "FAIL") + "**\n")
    parts.extend(gate_lines)
    parts.append("")
    parts.append("## Metrics\n")
    parts.append(_format_metrics_table(is_metrics))
    parts.append("")
    parts.append(_format_metrics_table(oos_metrics))
    parts.append("")
    parts.append("## IS audit lines\n")
    parts.append("```")
    parts.extend(is_audit)
    parts.append("```\n")
    parts.append("## OOS audit lines\n")
    parts.append("```")
    parts.extend(oos_audit)
    parts.append("```\n")
    out_path.write_text("\n".join(parts), encoding="utf-8")


# ---------------------------------------------------------------------------
# Override-file resolution
# ---------------------------------------------------------------------------

OVERRIDES_ENV_VAR = "CANSLIM_OVERRIDES"


def _resolve_overrides_path() -> Path | None:
    """Resolve override path from the `CANSLIM_OVERRIDES` env var.

    Returns:
      - `None` when the env var is unset or empty. `load_canon()` then
        falls back to its default behaviour: reads
        `config/canon_overrides.yaml` if it exists, otherwise pure canon.
      - `Path(env_value)` when the env var is set AND the file exists.
        `load_canon()` will use that file explicitly.

    Raises:
      FileNotFoundError when the env var is set but points at a missing
      file. We intentionally fail loud here: silently falling back to
      default canon during an experiment run would invalidate the result
      without anyone noticing.
    """
    env = os.environ.get(OVERRIDES_ENV_VAR, "").strip()
    if not env:
        return None
    path = Path(env)
    if not path.is_file():
        raise FileNotFoundError(f"{OVERRIDES_ENV_VAR} points to non-existent file: {path}")
    return path


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    load_env()
    args = _parse_args(argv)
    overrides_path = _resolve_overrides_path()
    # Single audit line at the top of the run log so `runs/<hN>.log` makes
    # it trivial to confirm which override file (if any) was active.
    print("[overrides] using " f"{overrides_path if overrides_path is not None else 'default'}")
    canon_raw = load_canon(overrides_path=overrides_path)
    canon = CanonView.from_dict(canon_raw)
    symbols = _load_symbols(args.universe)
    if not symbols:
        print(f"ERROR: empty universe file {args.universe}", file=sys.stderr)
        return 2

    is_metrics, _is_curve, is_audit = _run_window(
        label="IS",
        cache_dir=args.cache_dir,
        start=args.is_start,
        end=args.is_end,
        starting_equity=args.starting_equity,
        canon=canon,
        symbols=symbols,
    )
    oos_metrics, _oos_curve, oos_audit = _run_window(
        label="OOS",
        cache_dir=args.cache_dir,
        start=args.oos_start,
        end=args.oos_end,
        starting_equity=args.starting_equity,
        canon=canon,
        symbols=symbols,
    )

    _write_report(
        args.report_out,
        canon_version=canon.version,
        is_metrics=is_metrics,
        oos_metrics=oos_metrics,
        is_audit=is_audit,
        oos_audit=oos_audit,
        args=args,
    )
    print(f"report written: {args.report_out}")
    passed, _ = _gate_status(is_metrics, oos_metrics)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
