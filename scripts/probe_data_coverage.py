"""probe(data-coverage): cache sanity for A/C `no_*` fail reasons.

Read directly from the FMP parquet cache for each target symbol and
answer the four diagnostic questions from Issue #42:

  1. How many fiscal years of annual income are present? Compute the
     3y CAGR the A-gate would compute (or report the precise reason
     it cannot).
  2. How many quarters of quarterly income? List recent (period, EPS).
  3. For the latest accepted quarter, what YoY would the C-gate
     compute (or why not)?
  4. Are ROE values present in `key_metrics_annual`? If absent and
     the canon fallback is enabled, does `ratios_annual` carry one?

Strict probe-mode discipline: NO engine, NO scan, NO backtest, NO
canon edits. The script touches the workspace cache read-only and
writes one CSV row per symbol plus a human stdout summary. Runtime
~30-60 sec for 45 symbols.

The probe imports two private helpers from ``canslim.strategy.gates``
(`_income_frame_to_records`, `_latest_roe_from_frame`). They are
marked private because they are not part of the strategy contract,
but they are the deterministic bridge between parquet rows and the
public helpers in ``canslim.data.fundamentals``. Reusing them is
explicitly preferred by the brief over reimplementing the math:
the whole point of the probe is to report "what the gate sees".

Output schema is pinned in :data:`CSV_HEADER`. Downstream analysis
scripts grep these column names; treat as a stable contract.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from canslim.config import load_canon  # noqa: E402
from canslim.data.fmp_client import IncomeStatement  # noqa: E402
from canslim.data.fundamentals import (  # noqa: E402
    _as_eps_points,
    _eligible_by_accepted,
    annual_eps_cagr_3y,
    quarterly_eps_yoy,
)
from canslim.data.fundamentals_cache import FundamentalsEndpoint, load  # noqa: E402
from canslim.strategy.canon_view import CanonView  # noqa: E402
from canslim.strategy.gates import (  # noqa: E402
    _income_frame_to_records,
    _latest_roe_from_frame,
)

# Minimum fiscal years needed for a 3y CAGR (4 points, 3 spans).
_MIN_ANNUAL_FOR_CAGR: Final[int] = 4
# Minimum quarterly rows needed for a same-quarter-prior-year YoY.
_MIN_QUARTERLY_FOR_YOY: Final[int] = 5
# CAGR divisor-too-small threshold. PR39 saw a `c1.eps_yoy=-53230`
# artifact from a near-zero prior-year denominator; this floor
# characterises that pathology in the probe output.
_DIVISOR_FLOOR: Final[float] = 1e-3

# CSV schema pinned by Issue #42. Frozen contract.
CSV_HEADER: Final[tuple[str, ...]] = (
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


# ---------------------------------------------------------------------------
# Structured per-symbol record
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class SymbolCoverage:
    """One row of the probe output. Mirrors :data:`CSV_HEADER`."""

    symbol: str
    n_annual_years: int
    annual_years_present: str  # `,`-separated yyyy list
    annual_eps_diluted_list: str  # `,`-separated 4dp values, oldest -> newest
    computed_cagr_3y: float | None
    cagr_failure_reason: str
    n_quarterly_rows: int
    latest_q_period: str
    latest_q_eps: float | None
    yoy_prev_q_period: str
    yoy_prev_q_eps: float | None
    computed_yoy: float | None
    yoy_failure_reason: str
    has_roe_field: bool
    computed_roe: float | None
    roe_failure_reason: str

    def as_csv_row(self) -> tuple[str, ...]:
        """Render to the CSV column order of :data:`CSV_HEADER`."""

        def _f(value: float | None) -> str:
            return "" if value is None else f"{value:.6f}"

        return (
            self.symbol,
            str(self.n_annual_years),
            self.annual_years_present,
            self.annual_eps_diluted_list,
            _f(self.computed_cagr_3y),
            self.cagr_failure_reason,
            str(self.n_quarterly_rows),
            self.latest_q_period,
            _f(self.latest_q_eps),
            self.yoy_prev_q_period,
            _f(self.yoy_prev_q_eps),
            _f(self.computed_yoy),
            self.yoy_failure_reason,
            "1" if self.has_roe_field else "0",
            _f(self.computed_roe),
            self.roe_failure_reason,
        )


# ---------------------------------------------------------------------------
# Per-question diagnostics
# ---------------------------------------------------------------------------


def _diagnose_annual_cagr(  # noqa: PLR0911 — each early-return is a distinct verdict
    annual_rows: Sequence[IncomeStatement],
    *,
    as_of: date,
    require_all_positive: bool,
) -> tuple[float | None, str]:
    """Return (cagr_or_None, failure_reason). ``ok`` when cagr is non-None."""
    pts = _eligible_by_accepted(_as_eps_points(annual_rows), bar_date=as_of)
    if not pts:
        if annual_rows:
            return None, "stale_as_of"
        return None, "no_data"
    if len(pts) < _MIN_ANNUAL_FOR_CAGR:
        return None, "insufficient_rows"
    by_period = sorted(pts, key=lambda p: p.period_end)
    series = by_period[-4:]
    if require_all_positive and any(p.eps <= 0 for p in series):
        return None, "nan_value"
    first = float(series[0].eps)
    if abs(first) < _DIVISOR_FLOOR:
        return None, "divisor_too_small"
    cagr = annual_eps_cagr_3y(
        annual_rows, bar_date=as_of, require_all_positive=require_all_positive
    )
    if cagr is None:
        # `annual_eps_cagr_3y` short-circuits on (ratio <= 0) as well
        # \u2014 capture it here rather than mis-labelling.
        return None, "other:helper_returned_none"
    return cagr, "ok"


def _diagnose_quarterly_yoy(  # noqa: PLR0911 — each early-return is a distinct verdict
    quarterly_rows: Sequence[IncomeStatement],
    *,
    as_of: date,
) -> tuple[float | None, str, str, float | None]:
    """Return (yoy_or_None, failure_reason, prev_q_period, prev_q_eps).

    ``prev_q_period`` / ``prev_q_eps`` are set when the prior-year
    quarter could be located in the cache; an empty string / None pair
    means we never found a matching prior-year period.
    """
    pts = _eligible_by_accepted(_as_eps_points(quarterly_rows), bar_date=as_of)
    if not pts:
        if quarterly_rows:
            return None, "stale_as_of", "", None
        return None, "no_data", "", None
    if len(pts) < _MIN_QUARTERLY_FOR_YOY:
        return None, "insufficient_rows", "", None
    latest = max(pts, key=lambda p: p.accepted_date)
    target_year = latest.period_end.year - 1
    target_month = latest.period_end.month
    candidates = [
        p
        for p in pts
        if p.period_end.year == target_year and abs(p.period_end.month - target_month) <= 1
    ]
    if not candidates:
        return None, "no_data", "", None
    prior = max(candidates, key=lambda p: p.period_end)
    prev_period_str = prior.period_end.isoformat()
    prev_eps = prior.eps
    if abs(prior.eps) < _DIVISOR_FLOOR:
        return None, "divisor_too_small", prev_period_str, prev_eps
    yoy = quarterly_eps_yoy(quarterly_rows, bar_date=as_of)
    if yoy is None:
        return None, "other:helper_returned_none", prev_period_str, prev_eps
    return yoy, "ok", prev_period_str, prev_eps


def _diagnose_roe(
    cache_dir: Path,
    symbol: str,
    *,
    as_of: date,
    canon: CanonView,
) -> tuple[bool, float | None, str]:
    """Return (has_roe_field, computed_roe, failure_reason).

    ``has_roe_field`` is True when ``key_metrics_annual`` has at least
    one row with a non-None ``roe`` column at any period (regardless
    of as-of). It distinguishes "FMP gave us ROE somewhere" from "FMP
    gave us nothing".
    """
    km = load(cache_dir, FundamentalsEndpoint.KEY_METRICS_ANNUAL, symbol)
    has_field = False
    if not km.is_empty() and "roe" in km.columns:
        has_field = bool(km.select((km["roe"].is_not_null()).any()).to_numpy().ravel()[0])
    roe_value = _latest_roe_from_frame(km, bar_date=as_of)
    if roe_value is not None:
        return has_field, roe_value, "ok"
    if canon.a.roe_fallback_to_ratios:
        ratios = load(cache_dir, FundamentalsEndpoint.RATIOS_ANNUAL, symbol)
        if not ratios.is_empty() and "roe" in ratios.columns:
            has_field = has_field or bool(
                ratios.select((ratios["roe"].is_not_null()).any()).to_numpy().ravel()[0]
            )
        roe_value = _latest_roe_from_frame(ratios, bar_date=as_of)
        if roe_value is not None:
            return has_field, roe_value, "ok"
    if not has_field:
        return False, None, "no_data"
    return has_field, None, "stale_as_of"


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------


def probe_symbol(
    cache_dir: Path,
    symbol: str,
    *,
    as_of: date,
    canon: CanonView,
) -> SymbolCoverage:
    """Run all four diagnostics for one symbol. Pure read-only."""
    sym = symbol.strip().upper()
    annual_frame = load(cache_dir, FundamentalsEndpoint.INCOME_ANNUAL, sym)
    quarterly_frame = load(cache_dir, FundamentalsEndpoint.INCOME_QUARTER, sym)

    annual_rows = _income_frame_to_records(annual_frame)
    quarterly_rows = _income_frame_to_records(quarterly_frame)

    # Q1: annual coverage panel.
    annual_eligible = _eligible_by_accepted(_as_eps_points(annual_rows), bar_date=as_of)
    annual_eligible_sorted = sorted(annual_eligible, key=lambda p: p.period_end)
    annual_years_present = ",".join(
        sorted({str(p.period_end.year) for p in annual_eligible_sorted})
    )
    eps_list = ",".join(f"{p.eps:.4f}" for p in annual_eligible_sorted[-4:])
    cagr_value, cagr_reason = _diagnose_annual_cagr(
        annual_rows, as_of=as_of, require_all_positive=canon.a.require_all_positive
    )

    # Q2: quarterly coverage panel.
    q_eligible = _eligible_by_accepted(_as_eps_points(quarterly_rows), bar_date=as_of)
    if q_eligible:
        latest_q = max(q_eligible, key=lambda p: p.accepted_date)
        latest_q_period = latest_q.period_end.isoformat()
        latest_q_eps: float | None = latest_q.eps
    else:
        latest_q_period = ""
        latest_q_eps = None

    yoy_value, yoy_reason, prev_q_period, prev_q_eps = _diagnose_quarterly_yoy(
        quarterly_rows, as_of=as_of
    )

    # Q3 already folded into yoy_*. (The question's text decomposes
    # cleanly into Q2 + Q3; the CSV preserves the explicit split.)

    # Q4: ROE.
    has_roe_field, roe_value, roe_reason = _diagnose_roe(cache_dir, sym, as_of=as_of, canon=canon)

    return SymbolCoverage(
        symbol=sym,
        n_annual_years=len({p.period_end.year for p in annual_eligible_sorted}),
        annual_years_present=annual_years_present,
        annual_eps_diluted_list=eps_list,
        computed_cagr_3y=cagr_value,
        cagr_failure_reason=cagr_reason,
        n_quarterly_rows=len(q_eligible),
        latest_q_period=latest_q_period,
        latest_q_eps=latest_q_eps,
        yoy_prev_q_period=prev_q_period,
        yoy_prev_q_eps=prev_q_eps,
        computed_yoy=yoy_value,
        yoy_failure_reason=yoy_reason,
        has_roe_field=has_roe_field,
        computed_roe=roe_value,
        roe_failure_reason=roe_reason,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_symbols(args: argparse.Namespace) -> list[str]:
    if args.symbols_file is not None:
        lines = Path(args.symbols_file).read_text(encoding="utf-8").splitlines()
        return [ln.strip().upper() for ln in lines if ln.strip() and not ln.startswith("#")]
    if args.symbols is not None:
        return [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    raise SystemExit("error: pass --symbols-file OR --symbols")


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="probe_data_coverage",
        description=(
            "Cache sanity probe for A/C `no_*` fail reasons (Issue #42). "
            "Pure read-only: no engine, no backtest, no cache mutations."
        ),
    )
    p.add_argument(
        "--cache-dir",
        type=Path,
        required=True,
        help="FMP parquet cache directory (the same `--cache-dir` you pass to run_backtest).",
    )
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument(
        "--symbols-file",
        type=Path,
        default=None,
        help="Path to a newline-delimited symbol list (one per line; `#` comments ok).",
    )
    src.add_argument(
        "--symbols",
        type=str,
        default=None,
        help="Comma-separated symbols, e.g. `AAPL,MSFT,NVDA`.",
    )
    p.add_argument(
        "--csv-out",
        type=Path,
        required=True,
        help="Destination CSV path. Parent directory is created if missing.",
    )
    p.add_argument(
        "--as-of",
        type=date.fromisoformat,
        required=True,
        help=(
            "Treat the cache as observed at this date. Use 2024-06-30 to mirror "
            "the A4 IS window end; use 2026-05-11 for the OOS view."
        ),
    )
    return p.parse_args(argv)


def _write_csv(path: Path, rows: Sequence[SymbolCoverage]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_HEADER)
        for row in rows:
            writer.writerow(row.as_csv_row())


def _print_summary(row: SymbolCoverage) -> None:
    """Human-readable stdout summary, one block per symbol."""
    print(f"=== {row.symbol} ===")
    print(
        f"  annual: n_years={row.n_annual_years} years=[{row.annual_years_present}] "
        f"eps=[{row.annual_eps_diluted_list}] cagr={row.computed_cagr_3y} "
        f"reason={row.cagr_failure_reason}"
    )
    print(
        f"  quarterly: n_rows={row.n_quarterly_rows} latest_q={row.latest_q_period} "
        f"latest_eps={row.latest_q_eps} prev_q={row.yoy_prev_q_period} "
        f"prev_eps={row.yoy_prev_q_eps} yoy={row.computed_yoy} reason={row.yoy_failure_reason}"
    )
    print(
        f"  roe: has_field={row.has_roe_field} value={row.computed_roe} "
        f"reason={row.roe_failure_reason}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    symbols = _parse_symbols(args)
    if not symbols:
        print("error: empty symbol list", file=sys.stderr)
        return 2
    canon = CanonView.from_dict(load_canon())
    rows: list[SymbolCoverage] = []
    for sym in symbols:
        row = probe_symbol(args.cache_dir, sym, as_of=args.as_of, canon=canon)
        rows.append(row)
        _print_summary(row)
    _write_csv(args.csv_out, rows)
    print(f"wrote {len(rows)} rows to {args.csv_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
