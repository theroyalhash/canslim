# Probe: C/A fail-reason distribution

Diagnostic probe introduced by Issue #38 to make the upstream C/A
funnel of the Phase 4 A4 kitchen-sink backtest inspectable. PR32c
showed empirically that relaxing the armed-setup watchdog does NOT
lift trade count, because the bottleneck sits upstream in the
C-gate (current quarter) and A-gate (annual). This probe streams
every C/A fail tuple to a CSV so the next intervention can target
the actual binding constraint with data, not guesswork.

## Scope

- Strictly diagnostic. When the CLI flag is **absent**, the engine
  path is bit-identical to `main` — guaranteed by the existing 328-test
  suite passing unchanged plus a dedicated production-path-invariance
  test in `tests/test_probe_c_a_reasons_sink.py`.
- No canon edits, no gate-logic edits, no engine-ordering edits, no
  new tests outside the one new file (per Issue #38 acceptance).
- Findings go into a follow-up commit on this same branch after the
  VPS run completes — see "Findings" below (empty until the run).

## How to run

The VPS runbook (paths match the brief):

```bash
cd ~/canslim && git pull --ff-only && git checkout probe/p-ca-fail-reasons
uv sync --extra dev
mkdir -p runs/probe_p_ca_fail_reasons
nohup env CANSLIM_OVERRIDES=config/experiments/a4_kitchen_sink.yaml \
  .venv/bin/python -m scripts.run_backtest \
    --cache-dir data \
    --universe data/universe/symbols_phase4.txt \
    --is-start 2020-01-01 --is-end 2024-06-30 \
    --embargo-start 2024-07-01 --embargo-end 2024-07-31 \
    --oos-start 2024-08-01 --oos-end 2026-05-11 \
    --starting-equity 100000 \
    --progress-every 50 \
    --report-out runs/probe_p_ca_fail_reasons/report.md \
    --probe-c-a-reasons runs/probe_p_ca_fail_reasons/fails.csv \
    > runs/probe_p_ca_fail_reasons/stdout.txt 2>&1 &
```

Expected wall-clock: ~30–50 min, a bit slower than the bare A4 run
because of per-row CSV flush. Worst-case row count is bounded by
`(IS bars + OOS bars) × universe size × P(C or A fail)`; on the PR32b
A4 baseline that is in the order of 10⁷ rows. The file is
streaming-flushed so a kill leaves a valid prefix.

## Output schema

CSV at the path passed via `--probe-c-a-reasons`. Header is pinned
in code (`canslim.backtest.probe_ca_fails.CSV_HEADER`) and frozen by
the schema test — downstream analysis scripts can grep these column
names safely.

| Column         | Type     | Notes                                                              |
|----------------|----------|--------------------------------------------------------------------|
| `bar_date`     | ISO date | The bar on which `evaluate_all` was invoked.                       |
| `window`       | string   | `"IS"` or `"OOS"` (from `EngineConfig.window_name`).               |
| `symbol`       | string   | Uppercase ticker.                                                  |
| `letter`       | string   | Always `"C"` or `"A"` (filtered defensively in the sink).          |
| `reason`       | string   | Verbatim from `GateResult.reason`. E.g. `c1.eps_yoy=0.0823<0.15`.  |
| `metric_value` | float    | 6-decimal rendering of `GateResult.value`. Empty when `None`.      |

`reason` strings (current canon, see `canslim.strategy.gates`):

- **C-gate**: `c.bad_cache_dir`, `c.no_quarterly_income`, `c.no_yoy`,
  `c1.eps_yoy=<X.XXXX><<Y.YY>`, `c2.no_accel_history`,
  `c2.not_accelerating`.
- **A-gate**: `a.bad_cache_dir`, `a.no_annual_income`, `a1.no_cagr`,
  `a1.cagr=<X.XXXX><<Y.YY>`, `a2.no_ttm`, `a2.ttm=<X.XXXX><<Y.YY>`,
  `a3.no_roe`, `a3.roe=<X.XXXX><<Y.YY>`.

For the parametric reasons (`c1.eps_yoy`, `a1.cagr`, `a2.ttm`,
`a3.roe`) the `metric_value` cell is the actual numerator — useful
for distance-from-threshold histograms. For the no-data reasons
(`*.no_*`, `c.bad_cache_dir`) the cell is empty.

## Implementation note — short-circuit semantics

`evaluate_all` short-circuits at the first failing gate. So on a C
failure we do NOT see whether A would also have failed for the same
(bar, symbol). That is intentional: we want the **binding
constraint**, not a full hypothetical. The brief explicitly accepts
this trade-off; downstream analysis must remember that a `letter=C`
row says nothing about A, and a `letter=A` row tells us that C did
pass for that bar+symbol.

## Suggested analysis

```python
import polars as pl

df = pl.read_csv("runs/probe_p_ca_fail_reasons/fails.csv")

# Per-reason counts, IS vs OOS.
by_reason = (
    df.group_by(["window", "letter", "reason"])
      .len()
      .sort(["window", "letter", "len"], descending=[False, False, True])
)
print(by_reason)

# Distance-from-threshold for the parametric reasons.
parametric = df.filter(pl.col("metric_value") != "")
parametric = parametric.with_columns(pl.col("metric_value").cast(pl.Float64))
quantiles = (
    parametric.group_by("reason")
              .agg(
                  pl.col("metric_value").min().alias("min"),
                  pl.col("metric_value").quantile(0.10).alias("p10"),
                  pl.col("metric_value").quantile(0.50).alias("p50"),
                  pl.col("metric_value").quantile(0.90).alias("p90"),
                  pl.col("metric_value").max().alias("max"),
              )
)
print(quantiles)

# Top-20 symbols by no-data rejection.
no_data = df.filter(pl.col("reason").str.starts_with("c.no_quarterly") |
                    pl.col("reason").str.starts_with("a.no_annual"))
top = (no_data.group_by(["letter", "symbol"]).len()
              .sort("len", descending=True)
              .head(40))
print(top)
```

## Findings

_Filled in by a follow-up commit on this branch after the VPS probe
run completes. Until then, treat this section as empty and refer to
the raw CSV for any in-flight investigation._

## Out of scope (per Issue #38)

- No `config/canon.yaml` edits — the probe gathers evidence; any
  resulting canon-change ships in a separate `canon-change/...` PR
  per `docs/canon_change_lifecycle.md`.
- No gate-logic edits in `src/canslim/strategy/gates.py`.
- No engine ordering or scan-counter changes.
- No CI hook or automation around the probe — one-off diagnostic.
