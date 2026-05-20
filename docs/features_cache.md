# Features cache (Issue #44 Gap 3)

Strategy-invariant precomputed features at
`<cache_dir>/features/<SYMBOL>.parquet`. Producer is
`scripts/precompute_features.py`; consumers read via
`canslim.backtest.features_cache.load_features` /
`features_as_of`.

## Status

- **Shipped in PR #44**: producer script, read-only loader,
  PIT-safe ``features_as_of`` helper.
- **NOT wired into `engine_scan`** for the default canon path. Canon
  continues to recompute MA / slope / ATR in-place. Invariance over
  the existing 353 tests is the reason — adopting the cache from
  engine_scan would shift behaviour and risk byte-identity guarantees.

## Schema

Pinned in code by `FEATURE_COLUMNS` and frozen by
`tests/test_experiment_infra_prep.py::test_feature_columns_is_frozen_contract`:

| Column | Definition |
|---|---|
| `bar_date` | Trading date for this row. |
| `ma50` | 50-bar simple moving average of close. |
| `ma200` | 200-bar simple moving average of close. |
| `ma200_slope_50d` | `(ma200[t] - ma200[t-50]) / ma200[t-50]`. |
| `atr_14` | 14-bar mean of true range. |
| `mom_12_1` | `close.shift(21) / close.shift(252) - 1`. |
| `dollar_volume_50d` | 50-bar mean of `close * volume`. |
| `dollar_volume_200d` | 200-bar mean of `close * volume`. |
| `rs_rank_252` | Per-symbol 252-bar trailing return; cross-sectional rank lives in `canslim.strategy.rs_rating`. Variants compose. |

Rows below the rolling-window threshold carry `null`; consumers
filter.

## PIT safety

`features_as_of(cache_dir, symbol, bar_date=...)` only returns rows
with `bar_date <= the requested as-of`. The producer is responsible
for not writing future-dated rows (every value at row `i` is computed
purely from bars at indexes `<= i`).

## Adoption guidance for future variant PRs

A new variant that wants to read the cache should:

1. Add `load_features(cfg.cache_dir, sym)` early in its
   `evaluate_entry` — short-circuit with a sane fallback when the
   call returns `None` (cache miss for this symbol).
2. Use `features_as_of(cfg.cache_dir, sym, bar_date=ctx.bar_date)`
   for the single row it needs.
3. NOT mutate the cache. Producers ship in `scripts/`, never in
   `src/canslim/strategy/`.
4. Pin its read schema with a test against `FEATURE_COLUMNS` so
   schema drift is caught at CI rather than at backtest time.

## Producer runbook (owner-side, one-shot)

The script reads the bars cache symbol-by-symbol. Expected wall-clock
on the Phase 4 universe (~5700 symbols × ~8 years) is 2-3 hours on
the VPS. Run under `nohup` once after PR44 merges:

```bash
cd ~/canslim
git pull --ff-only
uv sync --extra dev
nohup .venv/bin/python -m scripts.precompute_features \
    --cache-dir data \
    --symbols-file data/universe/symbols_phase4.txt \
    --start 2018-01-01 \
    --force \
    > runs/precompute_features.log 2>&1 &
```

Re-runs without `--force` skip symbols whose parquet already exists,
so an incremental top-up (just add the new symbols to the symbols
file) is a no-op for previously-cached ones. A future PR may add
`--since-date` for trailing-row appends.

## Why the cache exists if no consumer ships yet

The PR closes infrastructure gaps now so the SEPA / momentum /
composite variant PRs can be small and surgical. Without this layer
each variant PR would re-derive MA200 / ATR / 12-1 momentum in
its own code, with its own subtle drift. One precompute path = one
source of truth.
