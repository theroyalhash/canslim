# Probe: data-coverage sanity for A/C `no_*` fail reasons

Diagnostic probe introduced by Issue #42 — a §4a follow-up to the PR39
C/A fail-reason CSV. PR39 surfaced that ~18% of all C/A fails are
**data-coverage** fails (`a1.no_cagr`, `c.no_yoy`,
`c.no_quarterly_income`, `a2.no_ttm`, `a3.no_roe`,
`c2.no_accel_history`) — and the top-20 offenders include mainstream
names that provably have ≥3 years of public filings. Three causes
need to be distinguished before any fix PR:

1. **Sparse FMP cache** for these symbols — fixable by a targeted
   `chore(data)` rerun of the cache populator. Cheap, high-leverage.
2. **FMP cache is fine, gate logic mis-rejects** — a bug in
   `evaluate_a` / `evaluate_c`. Highest-leverage fix.
3. **FMP genuinely lacks this data** — universe-pre-filter is the
   only fix; no data PR will help.

This probe reads the parquet cache directly and reports, per symbol,
which cause applies. It does NOT modify anything: no engine, no
backtest, no cache writes, no canon edits.

## Scope

- Strictly diagnostic. Behaviour-bit-identical to `main` if you never
  run it — `scripts/probe_data_coverage.py` is a standalone CLI, not
  wired into the engine path.
- No new tests outside `tests/test_probe_data_coverage.py`.
- No `src/` edits beyond the cosmetic helper reuse path (the probe
  imports two private helpers from `canslim.strategy.gates`,
  `_income_frame_to_records` and `_latest_roe_from_frame`, by name —
  no refactor; the brief explicitly allows this).
- Findings (the actual analysis) go into a follow-up commit on this
  same branch after the VPS run completes — see "Findings" below.

## How to run

Pure cache read, ~30-60 sec total for the 45 target symbols.

```bash
cd ~/canslim
git pull --ff-only
git checkout probe/p-data-coverage
uv sync --extra dev

mkdir -p runs/probe_p_data_coverage

# 40 PR39 offenders + 5 controls
cat > /tmp/probe_targets.txt <<'EOF'
RCL
GE
MT
FTAI
APG
REZI
CROX
TDC
WBT
INDV
STNE
CALX
TPC
OLN
WMS
OWL
THC
CRS
ANF
HOOD
BRSL
LB
RNA
PBR.A
CRH
KLIC
TTE
BAM
AGNT
LCA
STLA
SONO
SLAB
ASTH
SKY
PFGC
SSL
LSCC
RDS.B
STX
AAPL
MSFT
NVDA
META
GOOGL
EOF

.venv/bin/python -m scripts.probe_data_coverage \
    --cache-dir data \
    --symbols-file /tmp/probe_targets.txt \
    --as-of 2024-06-30 \
    --csv-out runs/probe_p_data_coverage/coverage.csv \
    2>&1 | tee runs/probe_p_data_coverage/stdout.txt
```

### Why `--as-of 2024-06-30`

We want to characterize the A4 IS window's view of these symbols
(IS end = 2024-06-30). For the OOS view (`--as-of 2026-05-11`), run
the command again with the alternate as-of and a different
`--csv-out` path. Comparing the two CSVs distinguishes recent IPOs
(IS fails but OOS passes) from structural cache gaps (both fail).

## Output schema

CSV at the path passed via `--csv-out`. Header pinned in code
(`scripts.probe_data_coverage.CSV_HEADER`) and frozen by the schema
test — downstream analysis scripts grep these column names safely.

| Column | Type | Notes |
|---|---|---|
| `symbol` | string | Uppercase ticker. |
| `n_annual_years` | int | Distinct fiscal years with eligible (`accepted_date ≤ as_of`) annual income rows. |
| `annual_years_present` | string | Comma-separated `yyyy` list. |
| `annual_eps_diluted_list` | string | Comma-separated 4-decimal EPS values, oldest → newest, last 4 only. |
| `computed_cagr_3y` | float | The CAGR the A-gate would compute (`annual_eps_cagr_3y`). Empty cell on failure. |
| `cagr_failure_reason` | enum | See verdict list below. |
| `n_quarterly_rows` | int | Eligible quarterly income rows. |
| `latest_q_period` | ISO date | Period-end of the most recently accepted quarter. Empty if none eligible. |
| `latest_q_eps` | float | EPS of that quarter. |
| `yoy_prev_q_period` | ISO date | Period-end of the matched prior-year quarter (the YoY denominator). |
| `yoy_prev_q_eps` | float | EPS of that prior-year quarter. Useful for spotting near-zero divisors. |
| `computed_yoy` | float | `quarterly_eps_yoy(...)`. |
| `yoy_failure_reason` | enum | See verdict list. |
| `has_roe_field` | 0/1 | True if `key_metrics_annual.roe` or `ratios_annual.roe` has at least one non-null row at any period (regardless of as-of). |
| `computed_roe` | float | `latest_roe(...)`. |
| `roe_failure_reason` | enum | See verdict list. |

### Failure-reason verdicts

Same enum on all three `*_failure_reason` columns:

| Verdict | Meaning |
|---|---|
| `ok` | Value computed; the gate would NOT have returned the corresponding `no_*` reason on this axis. |
| `no_data` | Empty parquet for this endpoint, or zero EPS points at any date. **Action: data PR** (re-populate FMP cache for this symbol). |
| `insufficient_rows` | Endpoint has data but fewer than the minimum required rows (4 annual for CAGR, 5 quarterly for YoY). **Action: confirm via FMP API whether more rows exist; if not, universe filter.** |
| `nan_value` | Required slot is None / non-positive when canon demands positive. For A-gate with `require_all_positive=true`, any negative annual year fires this. **Action: investigate whether this is a real loss-year (then symbol legitimately fails) or a data bug.** |
| `divisor_too_small` | The denominator in CAGR or YoY math is below `_DIVISOR_FLOOR` (1e-3). Produces the PR39 `-53230` artifact. **Action: introduce a floor in `c1.eps_yoy` and `a1.cagr` math, separate `chore(c1-floor)` PR.** |
| `stale_as_of` | Endpoint has data but every row is past `--as-of`. **Action: nothing — this is a recent IPO at IS-end; the OOS-view probe will show what evolved.** |
| `other:<short>` | Helper returned `None` for a reason not covered above. Inspect the raw cache. |

## Implementation notes

### How the probe reuses gate code

`scripts.probe_data_coverage` imports two private helpers from
`canslim.strategy.gates`:

- `_income_frame_to_records(pl.DataFrame) -> list[IncomeStatement]`
- `_latest_roe_from_frame(pl.DataFrame, *, bar_date) -> float | None`

These are the bridge between the parquet cache schema and the public
math helpers in `canslim.data.fundamentals` (`annual_eps_cagr_3y`,
`quarterly_eps_yoy`, `latest_roe`). Re-using them — rather than
reimplementing the parquet → record conversion — guarantees that the
probe verdict matches what `evaluate_a` / `evaluate_c` would observe
on the same bar.

The probe also imports `_as_eps_points` and `_eligible_by_accepted`
from `canslim.data.fundamentals` to compute the row-eligibility
diagnostics (e.g. distinguishing `no_data` from `insufficient_rows`
from `stale_as_of`). Same rationale: same eligibility filter the
gate uses.

### Why not call `evaluate_a` / `evaluate_c` directly

Two reasons:

1. The probe wants finer-grained verdicts than a `GateResult.reason`
   string carries. The brief's enum
   (`no_data` / `insufficient_rows` / `nan_value` / `divisor_too_small` /
   `stale_as_of` / `other`) maps onto the cascade INSIDE
   `annual_eps_cagr_3y` etc., not onto the cascade INSIDE
   `evaluate_a`. Parsing reasons back out would lose information.
2. Building a full `EntryContext` requires bars, RS table, AD
   snapshot, pattern match — all irrelevant to a data-coverage
   probe. The current design touches only the four fundamentals
   parquets per symbol.

## Suggested analysis (post-run)

```python
import polars as pl

df = pl.read_csv("runs/probe_p_data_coverage/coverage.csv")

# Per-reason counts across all 45 target symbols.
by_cagr = df.group_by("cagr_failure_reason").len().sort("len", descending=True)
by_yoy  = df.group_by("yoy_failure_reason").len().sort("len", descending=True)
by_roe  = df.group_by("roe_failure_reason").len().sort("len", descending=True)
print(by_cagr); print(by_yoy); print(by_roe)

# Highlight near-zero divisors (the PR39 -53230 artifact).
divisors = df.filter(pl.col("yoy_failure_reason") == "divisor_too_small")
print(divisors.select("symbol", "yoy_prev_q_period", "yoy_prev_q_eps"))

# Symbols with `no_data` on multiple axes — strong candidates for
# either universe pre-filter or targeted cache repopulate.
multi_gap = df.filter(
    (pl.col("cagr_failure_reason") == "no_data")
    & (pl.col("roe_failure_reason") == "no_data")
)
print(multi_gap.select("symbol"))
```

## Findings

_Filled in by a follow-up commit on this branch after the VPS probe
run completes. Until then, treat this section as empty and refer to
the raw CSV for any in-flight investigation._

## Decision tree the findings will drive

| Verdict pattern dominant | Next PR |
|---|---|
| `no_data` on most symbols across all three axes | `chore(data): targeted FMP repopulate for <N> sparse-cache symbols`. |
| `insufficient_rows` on most symbols, with control set clean | `chore(universe): add listing-age pre-filter to drop recent IPOs at scan time`. |
| `divisor_too_small` on a meaningful slice of `c.no_yoy` fails | `chore(gates): introduce 1e-3 EPS floor in `c1.eps_yoy` and `a1.cagr` math` (no canon-change needed; this is a numerical-stability fix). |
| `nan_value` on A3 ROE with `has_roe_field=1` but `computed_roe=None` (i.e. data exists but mostly nulls) | `chore(data): investigate FMP `ratios_annual` ingest for ROE coverage`. |
| Control symbols also fail | First, fix the probe. Something is wrong with how we read the cache, not with the cache itself. |

## Out of scope (per Issue #42)

- The `c1.eps_yoy` floor fix for the `-53230` artifact — separate
  `chore(gates)` PR after the probe characterises its prevalence.
- Any FMP cache re-populate.
- Universe pre-filter.
- Polars analysis of `runs/probe_p_ca_fail_reasons/fails.csv`
  itself — owner-side analysis, not engineer scope.
- Canon edits of any kind. The probe is meant to satisfy §4a
  *before* the next canon-change PR is opened, not to replace it.
