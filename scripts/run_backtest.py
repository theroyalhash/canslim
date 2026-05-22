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
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from canslim.strategy.variants.momentum import MomentumExitParams
    from canslim.strategy.variants.momentum_sector import SectorCapConfig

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
from canslim.backtest.probe_ca_fails import CAFailSink
from canslim.strategy.variants import StrategyVariant, get_variant, list_variants
from canslim.universe.runtime_filter import UniverseFilterFn, make_filter
from canslim.config import load_canon
from canslim.strategy.canon_view import CanonView
from scripts._bootstrap import load_env
from scripts._provenance import render_provenance_block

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
    # PR21 additions:
    p.add_argument(
        "--skip-is",
        action="store_true",
        help=(
            "Skip the in-sample window; only OOS is simulated. IS CLI args "
            "are still required (schema) but ignored. The report writes "
            "`IS: skipped (--skip-is)` and the Phase 3 GATE applies only to "
            "OOS metrics (drift / total trade-count checks are then skipped)."
        ),
    )
    p.add_argument(
        "--holdout-start",
        type=date.fromisoformat,
        default=None,
        help=(
            "Inclusive start of the holdout window. When set, OOS is split: "
            "the OOS report covers [oos-start, holdout-start - 1d]; a separate "
            "Holdout section covers [holdout-start, holdout-end]. The engine "
            "still runs ONE continuous simulation over [oos-start, oos-end] "
            "so positions carry state across the boundary; the split happens "
            "in the metrics layer only. Both --holdout-start and --holdout-end "
            "must be supplied together."
        ),
    )
    p.add_argument(
        "--holdout-end",
        type=date.fromisoformat,
        default=None,
        help="Inclusive end of the holdout window.",
    )
    # PR30: per-bar progress logging cadence. Stdout-only, no logging
    # framework. `0` disables it; tests and library callers stay silent.
    p.add_argument(
        "--progress-every",
        type=int,
        default=20,
        help=(
            "Emit a progress line every N bars (default 20). Set to 0 to "
            "disable. Progress lines are `print(..., flush=True)` so they "
            "appear in real-time under `nohup ... > stdout.txt 2>&1 &`."
        ),
    )
    # Issue #44 Gap 1 — pluggable strategy variant. Default `canon`
    # is the literal CAN SLIM cascade; future variants register in
    # ``canslim.strategy.variants``.
    p.add_argument(
        "--strategy-variant",
        type=str,
        default="canon",
        choices=list_variants(),
        help=(
            "Entry-gate cascade variant. 'canon' = literal CAN SLIM "
            "(default; current behaviour). Future variants register via "
            "src/canslim/strategy/variants/."
        ),
    )
    # Issue #44 Gap 2 — runtime PIT universe filter YAML.
    p.add_argument(
        "--universe-filter",
        type=Path,
        default=None,
        help=(
            "Optional path to a YAML file with runtime universe filter "
            "params (min_market_cap, max_market_cap, exclude_sectors, "
            "require_ipo_age_days). Applied PIT per bar. Default: None "
            "= no runtime filter."
        ),
    )
    # Issue #38 probe — optional diagnostic. When set, every C / A gate
    # failure tuple is streamed to the given CSV (single file for both
    # IS and OOS — the `window` column disambiguates). Bit-identical to
    # production when absent.
    p.add_argument(
        "--probe-c-a-reasons",
        type=Path,
        default=None,
        help=(
            "Optional path. When set, the engine streams every C or A "
            "gate failure as a CSV row (bar_date,window,symbol,letter,"
            "reason,metric_value). Diagnostic only — no effect on "
            "production behaviour when omitted (Issue #38)."
        ),
    )
    return p.parse_args(argv)


def _validate_holdout(args: argparse.Namespace) -> None:
    """Validate holdout window CLI inputs. Fails loud at startup.

    Rules:
      - Both --holdout-start and --holdout-end set, or neither. One alone is a typo.
      - holdout must lie strictly inside [oos-start, oos-end].
      - holdout-start <= holdout-end.
    """
    h_start = args.holdout_start
    h_end = args.holdout_end
    if (h_start is None) != (h_end is None):
        raise ValueError(
            "--holdout-start and --holdout-end must be supplied together " "(or both omitted)."
        )
    if h_start is None:
        return
    if h_start > h_end:
        raise ValueError(f"--holdout-start ({h_start}) must be <= --holdout-end ({h_end}).")
    if h_start < args.oos_start or h_end > args.oos_end:
        raise ValueError(
            f"holdout [{h_start}, {h_end}] must lie inside OOS "
            f"[{args.oos_start}, {args.oos_end}]."
        )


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
    progress_every: int = 0,
    ca_fail_sink: CAFailSink | None = None,
    strategy_variant: StrategyVariant | None = None,
    universe_filter: UniverseFilterFn | None = None,
    enable_breakeven_after_1r: bool = False,
    momentum_exit_params: "MomentumExitParams | None" = None,
    momentum_sector_cap: "SectorCapConfig | None" = None,
) -> tuple[BacktestMetrics, list[tuple[date, float]], list[str], object]:
    """Run the engine over one window.

    Returns (metrics, equity_curve, audit_lines, portfolio). The portfolio
    is returned alongside the curve so the caller can re-slice closed_trades
    when splitting an OOS window into OOS + holdout.

    ``ca_fail_sink`` (Issue #38) is opt-in: the CLI wrapper opens it
    once across both windows so a single CSV carries IS and OOS rows.
    """
    cfg = EngineConfig(
        cache_dir=cache_dir,
        start_date=start,
        end_date=end,
        starting_equity=starting_equity,
        canon=canon,
        symbols=symbols,
        window_name=label,
        progress_every=progress_every,
        ca_fail_sink=ca_fail_sink,
        strategy_variant=strategy_variant,
        universe_filter=universe_filter,
        enable_breakeven_after_1r=enable_breakeven_after_1r,
        momentum_exit_params=momentum_exit_params,
        momentum_sector_cap=momentum_sector_cap,
    )
    portfolio, equity_curve, audit = run_engine(cfg)
    metrics = compute_metrics(
        window_label=label,
        equity_curve=equity_curve,
        closed_trades=portfolio.closed_trades,
    )
    return metrics, equity_curve, audit, portfolio


def _split_oos_into_oos_and_holdout(
    *,
    equity_curve: list[tuple[date, float]],
    portfolio: object,
    holdout_start: date,
) -> tuple[BacktestMetrics, BacktestMetrics]:
    """Split a continuous OOS run into OOS (pre-holdout) + Holdout metrics.

    The engine runs ONE simulation across `[oos-start, oos-end]` so positions
    carry state across the boundary. Here we just re-slice the equity curve
    and the closed-trades log by `holdout_start` and recompute metrics on
    each slice independently.

    Trades are attributed by `exit_date`: a trade that opens before the
    boundary and exits after it counts toward Holdout. This matches the
    "trades you would have seen had you only looked at the holdout window"
    intuition.
    """
    pre_curve = [(d, e) for d, e in equity_curve if d < holdout_start]
    hold_curve = [(d, e) for d, e in equity_curve if d >= holdout_start]
    # portfolio.closed_trades is the source of truth; cast through getattr
    # so this helper stays decoupled from the Portfolio dataclass import.
    closed_trades = getattr(portfolio, "closed_trades", [])
    pre_trades = [t for t in closed_trades if t.exit_date < holdout_start]
    hold_trades = [t for t in closed_trades if t.exit_date >= holdout_start]
    oos_metrics = compute_metrics(
        window_label="OOS",
        equity_curve=pre_curve,
        closed_trades=pre_trades,
    )
    holdout_metrics = compute_metrics(
        window_label="Holdout",
        equity_curve=hold_curve,
        closed_trades=hold_trades,
    )
    return oos_metrics, holdout_metrics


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


def _gate_status(
    is_m: BacktestMetrics | None,
    oos_m: BacktestMetrics,
) -> tuple[bool, list[str]]:
    """Phase 3 GATE check.

    When `is_m is None` (--skip-is) the drift and total-trade-count checks
    are reported as `skipped` and are not part of the pass/fail decision.
    Only the OOS Calmar floor and OOS trade-count floor count in that mode.
    """
    lines: list[str] = []
    calmar_oos_ok = oos_m.calmar >= _PHASE3_GATE_MIN_CALMAR_OOS
    n_oos_ok = oos_m.n_trades >= _PHASE3_GATE_MIN_N_TRADES_OOS

    lines.append(
        f"- Calmar_OOS = {oos_m.calmar:.3f} "
        f"(>={_PHASE3_GATE_MIN_CALMAR_OOS} required) -> "
        f"{'PASS' if calmar_oos_ok else 'FAIL'}"
    )

    if is_m is None:
        lines.append("- Calmar drift = skipped (--skip-is)")
        lines.append("- n_trades_total = skipped (--skip-is)")
        lines.append(
            f"- n_trades_OOS = {oos_m.n_trades} "
            f"(>={_PHASE3_GATE_MIN_N_TRADES_OOS} required) -> "
            f"{'PASS' if n_oos_ok else 'FAIL'}"
        )
        passed = calmar_oos_ok and n_oos_ok
        return passed, lines

    drift = abs(is_m.calmar - oos_m.calmar) / is_m.calmar if is_m.calmar > 0 else float("inf")
    drift_ok = drift < _PHASE3_GATE_MAX_CALMAR_DRIFT
    n_total = is_m.n_trades + oos_m.n_trades
    n_total_ok = n_total >= _PHASE3_GATE_MIN_N_TRADES_TOTAL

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
    is_metrics: BacktestMetrics | None,
    oos_metrics: BacktestMetrics,
    holdout_metrics: BacktestMetrics | None,
    is_audit: list[str] | None,
    oos_audit: list[str],
    args: argparse.Namespace,
    provenance_block: str,
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    passed, gate_lines = _gate_status(is_metrics, oos_metrics)
    parts: list[str] = []
    parts.append("# CAN SLIM Phase 3 Backtest Report\n")
    # Provenance block first — self-auditing reports.
    parts.append(provenance_block.rstrip())
    parts.append("")
    parts.append(f"- canon.yaml version: `{canon_version}`")
    if is_metrics is None:
        parts.append("- IS window: skipped (--skip-is)")
    else:
        parts.append(f"- IS window: {args.is_start} -> {args.is_end}")
    parts.append(f"- Embargo: {args.embargo_start} -> {args.embargo_end}")
    if holdout_metrics is not None:
        # OOS window in the report reflects the post-split range, not the raw
        # CLI args. We compute the inclusive truncated end as one day before
        # holdout-start.
        oos_truncated_end = args.holdout_start - timedelta(days=1)
        parts.append(f"- OOS window: {args.oos_start} -> {oos_truncated_end}")
        parts.append(f"- Holdout window: {args.holdout_start} -> {args.holdout_end}")
    else:
        parts.append(f"- OOS window: {args.oos_start} -> {args.oos_end}")
    parts.append(f"- Warmup period: {WARMUP_TRADING_DAYS} trading bars")
    parts.append(f"- Starting equity: ${args.starting_equity:,.2f}")
    parts.append("")
    parts.append("## Phase 3 GATE\n")
    parts.append("**Result: " + ("PASS" if passed else "FAIL") + "**\n")
    parts.extend(gate_lines)
    parts.append("")
    parts.append("## Metrics\n")
    if is_metrics is None:
        parts.append("### IS\n\nskipped (--skip-is)\n")
    else:
        parts.append(_format_metrics_table(is_metrics))
    parts.append("")
    parts.append(_format_metrics_table(oos_metrics))
    parts.append("")
    if holdout_metrics is not None:
        parts.append("## \U0001f512 HOLDOUT " "(do not look at until finalist selected)\n")
        parts.append(_format_metrics_table(holdout_metrics))
        parts.append("")
    parts.append("## IS audit lines\n")
    parts.append("```")
    if is_audit is None:
        parts.append("(skipped)")
    else:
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
    _validate_holdout(args)
    overrides_path = _resolve_overrides_path()
    # Single audit line at the top of the run log so `runs/<hN>.log` makes
    # it trivial to confirm which override file (if any) was active.
    print("[overrides] using " + (str(overrides_path) if overrides_path is not None else "default"))
    canon_raw = load_canon(overrides_path=overrides_path)
    canon = CanonView.from_dict(canon_raw)
    symbols = _load_symbols(args.universe)
    if not symbols:
        print(f"ERROR: empty universe file {args.universe}", file=sys.stderr)
        return 2

    # Build the provenance block once: same canon dict, same args.
    provenance = render_provenance_block(
        canon_path=Path(__file__).resolve().parents[1] / "config" / "canon.yaml",
        canon_dict=canon_raw,
        overrides_path=overrides_path,
        universe_path=args.universe,
        argv=([sys.argv[0], *argv]) if argv is not None else sys.argv,
        # Issue #44 Gap 1 — emit the strategy-variant line in reports.
        strategy_variant=args.strategy_variant,
    )

    # Issue #44 Gap 1 — resolve the strategy variant once for both
    # windows. Default `canon` produces byte-identical behaviour to
    # the pre-PR44 default path.
    variant = get_variant(args.strategy_variant)

    # Issue #50 — resolve the variant-gated BE-after-1R exit flag.
    # Only the breakout52w variant reads it from its config; every
    # other variant keeps the canon-default OFF, preserving byte-
    # identity with pre-PR50 main.
    enable_be_after_1r = False
    if args.strategy_variant == "breakout52w":
        from canslim.strategy.variants.breakout52w import BreakoutParams

        enable_be_after_1r = BreakoutParams.from_yaml().exit_.enable_breakeven_after_1r

    # Issue #56 — resolve PR56 variant-gated knobs (ATR exit + sector
    # cap) for the momentum variant only. Every other variant sees
    # ``None`` for both kwargs which preserves canon-default behaviour
    # bit-for-bit.
    momentum_exit: "MomentumExitParams | None" = None
    momentum_sector: "SectorCapConfig | None" = None
    if args.strategy_variant == "momentum":
        from canslim.strategy.variants.momentum import MomentumParams
        from canslim.strategy.variants.momentum_sector import (
            SectorCapConfig,
            load_industry_map,
        )

        mom_params = MomentumParams.from_yaml()
        momentum_exit = mom_params.exit_
        if mom_params.sector.max_per_sector_group is not None:
            industry_map = load_industry_map(args.cache_dir)
            if industry_map:
                momentum_sector = SectorCapConfig(
                    max_per_sector_group=mom_params.sector.max_per_sector_group,
                    industry_by_symbol=industry_map,
                )
            else:
                print(
                    "[run_backtest] momentum sector cap requested but "
                    "universe.parquet is missing industry data; cap disabled.",
                    file=sys.stderr,
                )

    # Issue #44 Gap 2 — build the runtime universe filter from the
    # optional YAML. Absent flag = no filter = pre-PR44 behaviour.
    universe_filter: UniverseFilterFn | None = None
    if args.universe_filter is not None:
        import yaml  # local import keeps PyYAML out of the default import path

        filter_cfg = yaml.safe_load(args.universe_filter.read_text()) or {}
        universe_filter = make_filter(
            args.cache_dir,
            min_market_cap=filter_cfg.get("min_market_cap"),
            max_market_cap=filter_cfg.get("max_market_cap"),
            exclude_sectors=filter_cfg.get("exclude_sectors"),
            require_ipo_age_days=filter_cfg.get("require_ipo_age_days"),
        )
        print(f"[universe-filter] loaded {args.universe_filter}")

    # Issue #38 — open the probe sink once so a single CSV carries IS
    # and OOS rows. When the flag is absent ``probe_sink`` is None and
    # the engine path stays bit-identical to current main.
    probe_sink: CAFailSink | None = None
    if args.probe_c_a_reasons is not None:
        probe_sink = CAFailSink(path=args.probe_c_a_reasons)
        probe_sink.open()
        print(f"[probe] streaming C/A fails to {args.probe_c_a_reasons}")

    try:
        is_metrics: BacktestMetrics | None
        is_audit: list[str] | None
        if args.skip_is:
            is_metrics = None
            is_audit = None
        else:
            is_metrics, _is_curve, is_audit, _is_portfolio = _run_window(
                label="IS",
                cache_dir=args.cache_dir,
                start=args.is_start,
                end=args.is_end,
                starting_equity=args.starting_equity,
                canon=canon,
                symbols=symbols,
                progress_every=args.progress_every,
                ca_fail_sink=probe_sink,
                strategy_variant=variant,
                universe_filter=universe_filter,
                enable_breakeven_after_1r=enable_be_after_1r,
                momentum_exit_params=momentum_exit,
                momentum_sector_cap=momentum_sector,
            )

        oos_metrics, oos_curve, oos_audit, oos_portfolio = _run_window(
            label="OOS",
            cache_dir=args.cache_dir,
            start=args.oos_start,
            end=args.oos_end,
            starting_equity=args.starting_equity,
            canon=canon,
            symbols=symbols,
            progress_every=args.progress_every,
            ca_fail_sink=probe_sink,
            strategy_variant=variant,
            universe_filter=universe_filter,
            enable_breakeven_after_1r=enable_be_after_1r,
            momentum_exit_params=momentum_exit,
            momentum_sector_cap=momentum_sector,
        )

        holdout_metrics: BacktestMetrics | None = None
        if args.holdout_start is not None:
            # Re-slice the SAME continuous OOS run into OOS (pre-holdout) +
            # Holdout. The engine ran one simulation; positions carry state.
            oos_metrics, holdout_metrics = _split_oos_into_oos_and_holdout(
                equity_curve=oos_curve,
                portfolio=oos_portfolio,
                holdout_start=args.holdout_start,
            )

        _write_report(
            args.report_out,
            canon_version=canon.version,
            is_metrics=is_metrics,
            oos_metrics=oos_metrics,
            holdout_metrics=holdout_metrics,
            is_audit=is_audit,
            oos_audit=oos_audit,
            args=args,
            provenance_block=provenance,
        )
        print(f"report written: {args.report_out}")
        passed, _ = _gate_status(is_metrics, oos_metrics)
        return 0 if passed else 1
    finally:
        if probe_sink is not None:
            probe_sink.close()
            print(
                f"[probe] wrote {probe_sink.rows_written} C/A fail rows "
                f"to {args.probe_c_a_reasons}"
            )


if __name__ == "__main__":
    raise SystemExit(main())
