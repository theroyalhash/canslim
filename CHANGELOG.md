# Changelog

All notable changes to this project are documented here.
Format: Keep a Changelog. This project follows Semantic Versioning at the
package level (`src/canslim/__init__.py`).

## [Unreleased] — chore(docs): SOP v2 — probe-first + fast-path revert

### Docs

- `docs/canon_change_lifecycle.md`: new `§4a Probe-first law`
  requires every value-mutating canon-change PR to cite a
  probe-findings artifact establishing the binding constraint the
  change targets. Exceptions enumerated (first-of-phase key
  introductions, structural reshapes, reverts, explicit owner
  overrides logged in the changelog). Motivated by the empirical
  cost of the PR32c → PR32d cycle (~4 cycles for a guess-and-revert
  vs ~2 for probe-then-canon).
- `docs/canon_change_lifecycle.md`: new `§8a Fast-path revert`
  defines a shortened ceremony for reverts that mechanically
  restore a prior validated state (inverse-diff property, forward
  PR has no `**Validated**` line, no `src/` or test changes). Drops
  the standalone brief / deep-verify / baseline table / probe
  citation; keeps the branch + title conventions, changelog entry,
  `CHANGELOG.md` block, owner squash-merge, and green CI. PR32d
  added to §10 as the retroactive worked example.
- Header note bumps the SOP version to v2 (2026-05-20).

## [Unreleased] — PR32d: canon-change(n_gate) revert PR32c — empirical failure on A4

First SOP-driven canon-change revert. The PR32c relax
(`setup_window_days: 10 → 20`, `setup_invalidation_pct: 0.08 → 0.15`)
was measured against the PR32b baseline on VPS and produced no
meaningful trade-count improvement (95 → 100 total, 16 → 17 OOS) and
a regression on OOS equity ($-94,610 → $-93,139). Diagnostic: the
widened window blocks re-arm on the same symbol for longer, dropping
`armed_new` 34% and exactly cancelling the downstream conversion
improvement. Bottleneck is upstream of the watchdog — separate
streams.

### Changed

- `config/canon.yaml::n_gate.setup_window_days`: **20 → 10** (restore PR32a default)
- `config/canon.yaml::n_gate.setup_invalidation_pct`: **0.15 → 0.08** (restore PR32a default)

### Tests

- `tests/test_pr32a_canon_extension.py`: assertions restored to original PR32a defaults.

### Docs

- `docs/canon_changelog.md`: PR32c entry annotated with `**Validated 2026-05-20 — FAIL.**`; new PR32d entry appended with full diagnostic table and rationale.
- `docs/pr32_armed_setup_design.md`: header canon-param line synced.

### Out of scope

- No code changes (engine, scan, counters, armed_setups module untouched).
- No new canon keys (value-only revert, param count unchanged at 86).
- No upstream fixes for the diagnosed bottlenecks (`arm_buffer`, C/A gate funnel) — tracked as Phase 4.x probes.

## [Unreleased] — chore(docs): canon-change lifecycle SOP

Adds `docs/canon_change_lifecycle.md` — the in-repo procedural source
of truth for canon-change PRs (branch conventions, required diff
contents, review gate, post-merge validation flow, baseline registry,
revert protocol, honest accounting of not-yet-automated guardrails,
and PR32a / PR32b / PR32c as worked examples). Docs-only; no code,
no canon edits, no test changes, no CI hooks.

## [Unreleased] — PR32c: canon-change(n_gate) Armed Setup window relax

Follow-up canon-change PR after the PR32b A4 acceptance run
(`runs/phase4_pr32_a4/`, PR32b engine on A4 kitchen-sink overrides)
closed with 95 trades total / 16 OOS — short of the DoD #6 gate of
200/50. Armed funnel showed 45.6% expire rate and 35.4% invalidation
rate, both signalling that the PR32a defaults were too tight.

### Changed

- `config/canon.yaml::n_gate.setup_window_days`: **10 → 20**.
  Doubles the breakout watch horizon from ~2 weeks to ~4 weeks.
- `config/canon.yaml::n_gate.setup_invalidation_pct`: **0.08 → 0.15**.
  Widens the drift-invalidation threshold from 8% to 15% below pivot.

### Tests

- `tests/test_pr32a_canon_extension.py`: assertions updated to pin the
  new on-disk defaults (`setup_window_days == 20`,
  `setup_invalidation_pct == 0.15`). The override-injection test is
  unchanged in behaviour — verifies that the override path still
  reaches `CanonView` regardless of the on-disk default.

### Docs

- `docs/canon_changelog.md`: full entry for PR32c with the empirical
  funnel-breakdown table, rationale per param, and expected next-run
  effects.
- `docs/pr32_armed_setup_design.md`: header canon-param line updated.

### Out of scope

- No code changes (engine, scan, counters, armed_setups module).
- No new canon keys (value-only change, param count unchanged at 86).
- No fix for trade quality / Calmar / exit logic. Those are
  follow-ups after this canon-change is measured on the next A4 run.

## [Unreleased] — PR32b: feat(backtest) Armed Setup Watchdog (N-gate fix)

This closes the structural N2 wall diagnosed by the Phase 4 N-split
probe (A4 kitchen-sink IS 2020-01..2024-06 produced `fail_gates=74882`
with `N=10.3%` of failures and **0 trades**; 70% of N-failures were
n2 "close just below pivot" near-misses on confirmed O'Neil leaders).

The fix decouples pattern-detection day from breakout day with an
explicit per-symbol state machine: detect pattern → arm setup → watch
for `setup_window_days` (10) bars → fire when close > trigger AND
S/I/M still pass. Canon stays untouched at the gate-threshold level;
the two new canon params (`n_gate.setup_window_days`,
`n_gate.setup_invalidation_pct`) shipped in PR32a, not here.

### Added

- **`src/canslim/backtest/armed_setups.py` (new, ~250 LOC).**
  Frozen+slotted `ArmedSetup` dataclass capturing the geometry at arm
  time (pivot, right_wall, captured PatternMatch). Four module-level
  functions form the state machine:
  * `arm_new_setups` — push (symbol, pattern) pairs from the scan's
    arm-buffer into the dict; honours already-armed / already-held /
    blacklisted skip rules; computes trading-day expiry.
  * `process_armed_setups_passive` — expire / invalidate / drop
    delisted-or-held. Runs every bar after warmup, including
    regime-closed stretches.
  * `process_armed_setups_fire` — emit `EntryOrder` when close breaks
    pivot AND S-gate (volume) AND I-gate (A/D) pass. C, A, L are
    intentionally skipped; rationale documented in
    `docs/pr32_armed_setup_design.md` §5.
  * `dedup_and_cap_entries` — merge fired-from-armed first, then scan,
    capped at `max_open_positions - n_open()`.
- **`engine_scan.scan_candidates(..., arm_buffer=...)`.** New
  backwards-compat keyword. When provided, every symbol that passes
  alive+universe+RS+pattern+C+A+N1 but fails N2 specifically is
  appended as `(sym, PatternMatch)`. The return signature is unchanged.
- **`engine.EngineState` extension.** New `armed_setups: dict`,
  `trading_dates: list[date]`, `date_index: dict[date, int]`. The
  calendar fields are populated once in `run_engine` after
  `_build_calendar` so arm/expire compute in trading bars.
- **`engine._step` rewrite.** Existing A-I letters are preserved; new
  E2 step (passive cleanup) runs every post-warmup bar, and step I is
  split into I.1–I.5 (fire → scan → dedup armed → arm new → merged
  plan_entries with capacity cap). See
  `docs/pr32_armed_setup_design.md` §6 for the diagram.
- **`ScanCounters` extension.** Four new fields: `armed_new`,
  `fired_armed`, `expired_armed`, `invalidated_armed`. PR31 cascade
  fields and PR31 audit-line prefix are preserved verbatim; PR32b only
  appends `armed=(new=... fired=... expired=... invalidated=...)` to
  the tail of `to_audit_line` and four totals to `summary_lines`.
- **`tests/test_pr32_armed_setups.py`** (22 cases). Five test groups:
  ArmedSetup dataclass invariants (3), arm_buffer collection in
  scan_candidates (4), passive cleanup transitions (5), active fire
  success-and-failure modes (6), arming + dedup + capacity (4).
- **`tests/test_pr32_e2e_mini_backtest.py`** (1 case). Real engine
  run on a 270-bar SPY+AAPL in-memory cache; confirms the watchdog
  block is wired into every post-warmup `scan_funnel` line and into
  the window `scan_funnel_summary`.
- **`docs/pr32_armed_setup_design.md`** (new). Full architecture
  write-up: motivation, design alternatives table, state-machine
  diagram, transition reference, gate-skip rationale, bar-loop
  ordering, audit signal, resolved open questions, acceptance gate.

### Sample audit signal

```
scan_funnel bar=2024-06-12 not_alive=2018 held=3 blacklisted=0 no_row=0 fail_uni=2526 fail_rs=918 no_pattern=109 fail_gates=91 (C=51 A=24 N=10 S=3 L=2 I=1) pass=0 armed=(new=7 fired=2 expired=1 invalidated=0)
...
scan_funnel_summary window=IS bars=878 total_not_alive=1773504 ... fail_gates=76000 pass=0 armed_new=2150 fired_armed=287 expired_armed=1500 invalidated_armed=363
```

### Out of scope (per brief)

- No changes to `evaluate_n` or any other gate function.
- No changes to `patterns.py` (the pattern detector).
- No changes to `engine_fills.py` (`fill_pending` still owns next-bar-open).
- No new canon params here — they shipped in PR32a.
- No `canon.yaml` edits in this PR (ЗАКОН 2 preserved).
- **DoD #6** (A4 kitchen-sink rerun with `n_trades_OOS ≥ 50` /
  `n_trades_total ≥ 200`) is owner-side; out of sandbox. Documented
  acceptance runbook in the PR description.

## [Unreleased] — PR31: feat(backtest) gate rejection audit counter

New `src/canslim/backtest/scan_counters.py` plus instrumentation in
`engine_scan.scan_candidates` and `engine.run_engine`. Every bar that
actually invokes the scan now appends a parseable funnel line to
`state.audit_lines`; every window terminates with a two-line summary
covering totals and a percent breakdown of which CANSLIM gate killed
the most candidates. The cost is integer-bump-per-symbol-per-bar —
negligible vs. existing scan work — so the counters are always on; no
CLI flag.

This closes the diagnostic gap exposed by the Phase 4.1 baseline
(`0 trades over 1575 bars` with no audit beyond `engine_start` /
`engine_end`), and removes the need for the 5700-bundle full-universe
probe script. Future canon tuning can answer "which gate is killing
the strategy?" with `grep "scan_funnel" runs/<run>/report.md`.

### Added

- **`backtest/scan_counters.py`.** `ScanCounters` dataclass with one
  integer per rejection point (`not_alive`, `already_held`,
  `blacklisted`, `no_row`, `fail_universe`, `fail_rs`, `no_pattern`,
  `fail_gates`, `pass_all`) and a per-gate breakdown for the
  C/A/N/S/L/I leg (incremented only on the first failing letter
  returned by `evaluate_all`). `record_gate_failure` silently drops
  unknown letters so future canon changes do not blow up the audit
  path. `add` aggregates in-place. `to_audit_line(bar_date)` renders
  the per-bar line. `summary_lines(label, n_bars, totals)` renders the
  two-line window summary with `gate_breakdown_pct` expressed as a
  share of `fail_gates`.
- **`engine_scan.scan_candidates(..., counters=None)`.** Backwards-compat
  keyword. When omitted, a local instance is allocated and discarded.
  The return signature (a `list[tuple[str, float]]`) is unchanged.
- **`engine.py` wiring.** `EngineState` carries `scan_funnel_total:
  ScanCounters` and `n_scan_bars: int`. `_step` allocates a per-bar
  counter, appends `to_audit_line(bar_date)` to `audit_lines`, and
  folds the result into the running total. `run_engine` emits the
  two-line summary just before the `engine_end` line.
- **`tests/test_scan_counters.py`** (16 cases). Unit tests for
  defaults, `record_gate_failure` known/unknown letters, in-place
  `add` aggregation, the audit-line contract, the summary-line
  contract, and the safe-by-zero-`fail_gates` percent path.
  Functional tests build hand-rolled `SymbolBundle`s and drive
  `scan_candidates` through `not_alive`, `already_held`, `blacklisted`,
  `fail_universe` (low price), `fail_rs` (low rating + missing
  rating), and `no_pattern` paths without a fundamentals cache. One
  real `run_engine` invocation on the 12-bar in-memory cache from
  PR30 confirms the summary lines land in `audit_lines` end-to-end
  even when `scan_candidates` was never reached (under the 252-bar
  warmup gate, `n_scan_bars=0` produces an all-zero, percent-safe
  summary block).

### Sample output

```
engine_start dates=2020-01-02..2024-06-28 n_bars=1130 effective_signal_start=2020-12-31 warmup_bars=252 n_symbols=5662
scan_funnel bar=2020-12-31 not_alive=2018 held=0 blacklisted=0 no_row=0 fail_uni=2526 fail_rs=918 no_pattern=109 fail_gates=91 (C=51 A=24 N=10 S=3 L=2 I=1) pass=0
scan_funnel bar=2021-01-04 not_alive=2014 held=0 blacklisted=0 no_row=0 fail_uni=2533 fail_rs=921 no_pattern=107 fail_gates=87 (C=44 A=27 N=4 S=8 L=3 I=1) pass=0
...
scan_funnel_summary window=IS bars=878 total_not_alive=1773504 ... fail_gates=76000 pass=0
gate_breakdown_pct: C=58.3% A=24.1% N=11.5% S=4.2% L=1.4% I=0.5%
engine_end equity=100000.00 n_open=0 n_closed=0
```

### Out of scope

- No strategy or canon changes. `config/canon.yaml` is untouched.
- No stdout output. PR30 owns stdout; PR31 only writes to `audit_lines`.
- No new CLI flag — counters are always on (cost is negligible).
- `scan_candidates` shape is preserved beyond the new keyword argument.

## [Unreleased] — PR30: feat(backtest) per-bar progress logging

New `src/canslim/backtest/progress.py` and a `--progress-every` CLI
flag on `scripts/run_backtest.py`. The engine main loop now emits
`print(..., flush=True)` banners and per-bar progress lines so
`nohup ... > stdout.txt 2>&1 &` runs are observable in real time. Off
by default in the library layer (`EngineConfig.window_name=""`,
`progress_every=0`) so existing engine callers and tests stay silent.

### Added

- **`backtest/progress.py`.** `ProgressReporter` dataclass with three
  lifecycle hooks: `start_banner`, `maybe_log`, `end_banner`. Disabled
  when `window_name` is empty OR `progress_every <= 0`. ETA is a
  linear extrapolation of elapsed wall time. Output is committed to
  `stdout` with `flush=True` so it survives nohup buffering.
- **`EngineConfig.window_name: str = ""`** and
  **`EngineConfig.progress_every: int = 0`.** Wired into
  `run_engine` around the bar loop. New `EngineState.last_candidates_count`
  is set by `_step` after `scan_candidates` so the progress line can
  report it without changing existing helper signatures.
- **`scripts/run_backtest.py --progress-every INT`** (default `20`,
  `0` disables). The flag is threaded through `_run_window` to the
  engine and applies to both IS and OOS runs.
- **`tests/test_engine_progress.py`** (13 cases): format helper unit
  tests; reporter cadence + disabled-by-default semantics; a real
  `run_engine` invocation on a 12-bar in-memory SPY+AAPL parquet
  cache, capturing stdout via `capsys` and asserting the banner +
  progress-line shape; CLI argparse defaults.

### Sample output

```
=== Starting window IS: 2020-01-02 -> 2024-06-28 (1130 trading days) ===
[window=IS bar=20/1130 (1.8%) elapsed=00m08s eta=07m24s positions=0 candidates=4]
[window=IS bar=40/1130 (3.5%) elapsed=00m17s eta=07m51s positions=1 candidates=7]
...
=== Finished window IS in 01h12m: trades=87, final_equity=125430.12 ===
```

### Out of scope

- `patterns.py` / `detect_cup_with_handle` profiling and optimization
  (target of PR31).
- Coverage-gate scoping for narrow test runs (target of PR32).
- No strategy, gate, or canon changes. `config/canon.yaml` is untouched.

## [Unreleased] — PR26: fix(fmp) acceptedDate guard + pit_estimated flag

Closes #26. Two surgical defects fixed in `src/canslim/data/` plus a
one-shot cache migration script. `src/canslim/strategy/`, `config/canon.yaml`,
and `scripts/sync_fundamentals.py::ENDPOINT_ANNUAL_LIMIT` are unchanged.

Background: a VPS audit (`pit_anchor_audit.py`) found ~21% of cached
income rows (33 329 quarterly + 10 287 annual) with `accepted_date <=
period_end` and `pit_estimated=False` — functionally equivalent to
anchoring on `period_end` and silently learning earnings facts on the
day they were earned, before they were filed. This is the v1 Calmar-leak
failure mode, gated by SPEC § A-gate a3 and the `fmp_client` docstring.

### Fixed

- **Defect 1.** FMP ships non-credible `acceptedDate` values for delisted
  / foreign / cash-fund symbols (midnight America/New_York timestamp on
  or just before the period_end day; `fillingDate=null`). The old
  `_parse_income` accepted any non-missing `acceptedDate` field and the
  call-site filter only rejected `acceptedDate not in row`. Three
  guards now route the row through the cache fallback:
  - `acceptedDate` missing / `None` / empty / whitespace string
  - `acceptedDate` parses but `.date() <= period_end` (filing cannot
    pre-date the period it reports on)
  - `acceptedDate` does not parse at all
  The row keeps its financial data; only the PIT anchor is voided
  (`accepted_date=None`) so `_pit_anchor` in `fundamentals_cache` writes
  `period_end + 45 days` with `pit_estimated=True` (existing fallback path).
- **Defect 2.** Same guard applied to `_parse_key_metric` (defensive).
  Cache-write path (`metrics_to_rows` / `metrics_rows_to_frame`) is
  unchanged — it already honoured `_pit_anchor`'s `(_, True)` return
  correctly. The 100% `pit_estimated=False` signature on existing
  key-metrics / ratios parquet is value-correct (rows already sit at
  `period_end + 45d`); only the flag is stale.
- `IncomeStatement.accepted_date` type widened from `datetime` to
  `datetime | None`. Two callers updated:
  - `_as_eps_points` skips rows with `accepted_date=None` (defensive;
    in practice every IncomeStatement here is rehydrated from parquet
    where `_pit_anchor` has already replaced None with the fallback).
  - `income_statement` call-site sorts None-anchored rows first via a
    `(is_not_none, anchor or _MIN_DATETIME)` key so the cache fallback
    runs deterministically.

### Added

- `scripts/migrate_pit_estimated_flag.py` — one-shot, idempotent. Walks
  `data/fundamentals/key_metrics_annual` + `ratios_annual`, flips
  `pit_estimated` False -> True on rows whose `accepted_date` sits
  exactly at `period_end + 45 days`. A real filing never lands on the
  45th day, so the migration cannot misfire. Re-running is a no-op.
  Exits 1 on filesystem / parquet error so a partial migration is
  detectable in the runbook. ~2 minutes on the VPS.
- `tests/test_fmp_acceptedDate_guard.py` (20 cases): the 12 cases listed
  in the brief plus a parametrised truth-table for `_accepted_date_or_none`
  (7 inputs) and a `_parse_key_metric` defensive-guard test. Covers the
  full guard contract, `_pit_anchor` invariant, end-to-end parquet
  round-trip on `pit_estimated`, and the migration script (idempotency,
  real-filing safety).

### Not changed

- `src/canslim/strategy/` (verified: `git diff main -- src/canslim/strategy/`
  empty).
- `config/canon.yaml` (verified empty diff).
- `scripts/sync_fundamentals.py` — no `--endpoints` flag added (out of
  scope per brief; the existing `--symbols` mechanism is the supported
  resync path).
- `_pit_anchor` semantics (still: `None` in -> `period_end + 45d, True`).
- `pit_estimated` field name / semantics.

### CI

- 267 tests pass (was 247 in PR25; +20 new). Coverage 87.48%.
- `make ci-local` green on pinned `ruff==0.8.6` + `mypy==1.14.1`.

### After merge — VPS runbook

1. `git pull --ff-only`
2. `python scripts/migrate_pit_estimated_flag.py 2>&1 | tee runs/migrate_pit_flag.txt` (≤ 2 minutes; key-metrics + ratios only).
3. **Income endpoints need full resync** (value-wrong parquet, ~43k rows). The existing `sync_fundamentals.py` accepts `--symbols` only; the owner picks the subset switch they prefer. Suggested:
   `python -m scripts.sync_fundamentals --symbols "$(cat data/universe/symbols_phase3.txt | tr '\n' ',')" 2>&1 | tee runs/sync_income_resync.txt`
   (~1 hour on the VPS).
4. Re-run `pit_anchor_audit.py`. Expected: `real_leak_rows == 0` on income endpoints; key-metrics / ratios show `pit_estimated=True` on all 88460 rows.

## [Unreleased] — PR24: fix(config) deep-merge overrides + recursive type-check

**Bug.** `load_canon()` called `canon.update(overrides)` — a shallow
merge. Any nested override

```yaml
a_gate:
  a1_require_all_positive: false
```

replaced the **whole** `a_gate` section with a one-key dict, dropping
`a1_min_eps_cagr_3y`, `a2_min_ttm_eps_yoy`, and friends. The downstream
`CanonView.from_dict()` then exploded with `KeyError: 'a1_min_eps_cagr_3y'`.
This blocked every experiment that overrides a single field inside a
section (H1–H5 in `docs/experiment-pipeline.md` all hit this).

### Fixed

- New private helper `canslim.config._deep_merge()` — recursive merge
  where overlay wins for non-dict values and dicts merge by key. Returns
  a new dict; never mutates inputs. Lists REPLACE rather than concat
  (overrides supply the full replacement list). `None` in the overlay
  propagates through (deliberate null override). Depth is unbounded.
- `load_canon()` now ends with `return _deep_merge(canon, overrides)`
  instead of `canon.update(...); return canon`. Signature unchanged.
- New private helper `canslim.config._validate_types_recursive()`
  walks canon/override pairs and collects every scalar type mismatch
  with a dotted path (e.g. `a_gate.a1_require_all_positive: canon=bool,
  override=int`). `bool` is checked explicitly so `1` cannot sneak in
  where canon says `True`. `int`/`float` widen into each other (canon
  `1` -> override `1.0`).
- `_validate_overrides()` keeps the top-level unknown-key check and now
  delegates type comparison to `_validate_types_recursive()`. Additive
  top-level keys (none today) skip the recursive check since they have
  no canon stencil.

### Tests

- `tests/test_config_overrides.py`: +7 cases. All 9 previously-green
  cases still pass without modification.
  - `test_deep_merge_preserves_sibling_keys` — the exact issue #24 regression.
  - `test_deep_merge_three_levels` — depth > 2 still works.
  - `test_deep_merge_list_replaces_not_concats`.
  - `test_deep_merge_none_override_sets_null`.
  - `test_recursive_type_mismatch_raises` — dotted path in error message.
  - `test_recursive_bool_vs_int_caught` — the subclass trap.
  - `test_repro_h1_override_loads_cleanly` — end-to-end with real
    `config/canon.yaml` + `CanonView`, asserts the sibling that used to
    KeyError is preserved.

### Not changed

- `src/canslim/strategy/` byte-identical to PR23 (verified via `git diff
  main -- src/canslim/strategy/` returning empty).
- `load_canon()` signature unchanged.
- `_ADDITIVE_OVERRIDE_KEYS` whitelist unchanged (still empty).
- `docs/experiment-pipeline.md` unchanged — the nested-key examples
  there were always correct, they just needed deep-merge to actually work.

### CI

- 247 tests pass (was 240 in PR22 / PR23 baseline; +7 new).
- `make ci-local` green on pinned ruff 0.8.6 + mypy 1.14.1.
- Coverage 87.37%.

## [Unreleased] — PR21: pipeline hardening (provenance, --skip-is, --holdout, doc fixes)

Follow-up on PR20. Closes #21. No `src/canslim/` behaviour changed; this
is docs + `scripts/` infra.

### Fixed

- `docs/experiment-pipeline.md` rewritten end-to-end:
  - **Override-key bug.** H1–H5 examples now use nested keys
    (`a_gate:\n  a1_require_all_positive: false`) matching the actual
    canon.yaml structure. Old flat keys were silently rejected by
    `_ADDITIVE_OVERRIDE_KEYS` whitelist.
  - **Sanity-check examples.** All `c['a']['require_all_positive']`
    rewritten to `c['a_gate']['a1_require_all_positive']`. Same for
    `min_eps_cagr_3y`.
  - **Monkey-patch section removed.** PR20's `CANSLIM_OVERRIDES` env
    var is now documented as the only activation path.

### Added (docs)

- Section `Pre-registration` formalising the `runs/<hN>_preregister.md`
  contract: sha256 of override file, hypothesis statement, kill criteria
  by stage, holdout-checkbox. File commits; thresholds frozen at
  pre-registration time.
- Section `Stage funnel semantics` separating Stage 1 (signal generation)
  from Stage 2 (portfolio outcome) so Stage 2 fails do not get retro-
  framed as Stage 1 fails.
- `Stage 2 sample year` switched to two regimes (2018 volatile +
  2021 trend).
- `Classification B threshold` redefined as "dominant gate fail-reason
  >= 2x next most frequent".
- `runs/HYPOTHESES.md` register format described (append-only).

### Added (infra)

- `scripts/_provenance.py` — `render_provenance_block()` builds an
  8-field Markdown header for every backtest report (timestamp UTC,
  git SHA + clean flag, Python version, canon.yaml sha256, override
  file + sha256, universe count + sha256, CLI args echo, effective
  canon snapshot truncated to 60 lines).
- `scripts/run_backtest.py --skip-is` flag. IS CLI args still required
  (schema) but the IS run is skipped; report writes
  `IS window: skipped (--skip-is)` and `### IS\n\nskipped`; Phase 3
  GATE drops drift / total-trades checks for that run.
- `scripts/run_backtest.py --holdout-start / --holdout-end` flags.
  Validation rules:
  - Both supplied together, or neither.
  - holdout-start <= holdout-end.
  - Holdout interval lies inside the OOS interval.
  The engine runs ONE continuous simulation over `[oos-start, oos-end]`
  so positions carry state across the boundary. The split into OOS
  (truncated) + Holdout metrics happens post-fact in
  `_split_oos_into_oos_and_holdout()` by re-slicing `equity_curve` and
  `closed_trades` by `holdout-start`. Holdout section in the report is
  prefixed with a lock emoji and the line "do not look at until
  finalist selected".

### Added (tests)

- `tests/test_run_provenance.py` — 5 cases (8-field presence, git SHA
  matches `git rev-parse HEAD`, canon sha256 matches independent
  compute, CLI args echo, snapshot round-trips through `yaml.safe_load`).
- `tests/test_run_backtest_skip_is.py` — 6 cases (argparse default,
  flag-on, gate drops drift/total checks, gate still fails on OOS floor,
  report renders skipped marker, report without flag renders both).
- `tests/test_run_backtest_holdout.py` — 9 cases (neither flag, only
  one flag x2, outside OOS, inverted range, valid combo, curve+trades
  partition, simulation continuity preserved across boundary, report
  shows locked-lid section with truncated OOS window).

### Not changed

- `src/canslim/` byte-identical to PR17. No engine, gates, or canon code
  touched.
- `load_canon()` signature unchanged.
- `CANSLIM_OVERRIDES` env var logic unchanged.
- `runs/<hN>_preregister.md` and `runs/HYPOTHESES.md` not auto-generated
  — process files, filled by hand per the doc spec.

### CI

- 240 tests pass (was 220 in PR20; +20 across the three new test files).
- `make ci-local` green on pinned ruff 0.8.6 + mypy 1.14.1.
- Coverage 87.56%.

## [Unreleased] — PR19: experiment pipeline doc + CANSLIM_OVERRIDES env var

Two tightly-coupled additions on top of the PR17 baseline:

### Added

- `docs/experiment-pipeline.md` — formal pipeline for shipping parameter
  experiments. Codifies the project law (no `src/` changes for
  experiments), the PR13 baseline numbers, the four-stage funnel (Stage 1
  diag → Stage 2 1-year sample → Stage 3 OOS → Stage 4 full), the H1–H5
  hypothesis backlog with override keys, the new-hypothesis protocol,
  stop-criteria, and operational discipline (override files not
  committed, nohup, `runs/<hN>_*.md`). Cross-references the env-var
  activation path below.
- `CANSLIM_OVERRIDES` environment variable in `scripts/run_backtest.py`:
  - Unset or empty — unchanged behaviour (reads
    `config/canon_overrides.yaml` if present, else pure canon).
  - Set to a path that exists — `load_canon(overrides_path=<env>)` is
    called explicitly, so experiments can swap override files without
    touching code or the default override file.
  - Set to a path that does NOT exist — raises `FileNotFoundError` at
    startup. No silent fallback; we never invalidate an experiment run
    by quietly switching to defaults.
  - Audit line `[overrides] using <path or "default">` is printed to
    stdout at run start, so `runs/<hN>.log` makes the active canon
    obvious without grep.
- `tests/test_run_backtest_overrides.py` — 7 cases covering env-var
  resolution (unset / empty / whitespace / valid file / missing file),
  a smoke test that wires resolution through `load_canon()` against a
  tmp_path canon + override pair, and stdout-contract assertions for
  the audit log line.

### Not changed

- No CLI flag for the override path. Env var is sufficient for the
  nohup-chained experiment runner and keeps the surface small. If a
  flag becomes useful later, ship it as a separate mini-PR.
- `canslim.config.load_canon()` signature already accepts
  `overrides_path` keyword — we did not change it.
- Diag scripts are inline Python; they call `load_canon(overrides_path=)`
  directly and don't need the env-var path.

### CI

- `make ci-local` green on pinned ruff 0.8.6 + mypy 1.14.1.
- 220 tests pass (213 from PR17 + 7 new env-var tests).
- Coverage 87.37%.

## [Unreleased] — PR17: Revert O'Neill A1 exception clause (system code)

Project law: the code in `src/` must implement literal CAN SLIM (PR13
baseline). Parameter experiments live ONLY in `config/canon_overrides*.yaml`
via the generic merge mechanism. PR15 violated that law by introducing
the O'Neill exception clause as new code under the cover of "override
mechanism". PR17 separates the two cleanly.

### Removed (specific PR15 O'Neill code)

- `canslim.data.fundamentals.evaluate_a1_o_neill()` function.
- `canslim.data.fundamentals.A1Result` dataclass.
- `canslim.data.fundamentals.MIN_ANNUAL_ROWS_FOR_5Y_EXCEPTION` constant.
- Routing branch in `canslim.strategy.gates.evaluate_a` (the
  `if canon.a.max_negative_years_in_5y > 0` path); the literal
  `annual_eps_cagr_3y` path is now the only A1 codepath.
- `max_negative_years_in_5y` and `require_recent_high_year` fields from
  `canslim.strategy.canon_view._AGate`.
- Both additive keys from `canslim.config._ADDITIVE_OVERRIDE_KEYS` (set is
  now empty by convention).
- Active entries in `config/canon_overrides.yaml` (file kept as a
  comment-only placeholder so the merge path stays exercised).
- `tests/test_a1_o_neill_exception.py` deleted in full.

### Kept (generic override infrastructure)

- `canslim.config.load_canon()` shallow-merge of `canon_overrides.yaml`
  on top of `canon.yaml` (canonical-key overrides path).
- `canslim.config.load_canon_pure()`.
- `_ADDITIVE_OVERRIDE_KEYS` whitelist mechanism (empty set now, ready to
  accept future additive keys with paired `docs/canon-changes.md` entry).
- Forcing-function test that any additive key must appear in
  `docs/canon-changes.md` before being added to the whitelist.
- `tests/test_config_overrides.py` updated to cover the generic merge
  with a canonical-key fixture instead of the removed O'Neill keys.

### Behaviour

After merge, system behaviour equals PR13 baseline byte-identical. The
backtest will return to 0-trade output until a future PR ships an
experiment via canonical-key overrides (e.g. relaxing
`a1_require_all_positive` or adjusting `a1_min_eps_cagr_3y`).

### CI

- 220 tests pass (was 221 in PR15; eight A1-specific tests removed,
  seven `test_config_overrides` tests rewritten on canonical-key fixture).
- `make ci-local` green on pinned `ruff==0.8.6`, `mypy==1.14.1`.

## [Unreleased] — PR15: Canon override mechanism + O'Neill A1 exception clause

Phase 3 backtest on PR13 HEAD produced 0 trades across the 4,916-symbol
universe for 2017-2022 IS / 2023-2026 OOS. Diagnostic confirmed the literal
3-year-all-positive A1 rule eliminates the majority of the universe whenever
the lookback includes FY2020 (COVID negative-EPS year). The O'Neill book
contains an explicit exception clause that our PR13 implementation did not
apply, so PR13 was stricter than the canon it claimed to follow.

### Added

- `config/canon_overrides.yaml` — operational deviations from O'Neill
  literal. canon.yaml stays IMMUTABLE.
- `canslim.config._ADDITIVE_OVERRIDE_KEYS` — explicit whitelist for
  override keys that are not in canon.yaml. Unknown keys raise ValueError
  at load time. Type mismatches against canon also fail loud.
- `canslim.config.load_canon_pure()` — returns canon.yaml without any
  overrides. For tooling/diff display.
- `canslim.data.fundamentals.evaluate_a1_o_neill()` + `A1Result` — pure
  function implementing the exception clause. Returns `A1Result(passed,
  reason, cagr)` with stable fail-reason strings
  (`a1.insufficient_5y_history`, `a1.too_many_negative_years_in_5y=<n>`,
  `a1.not_recent_high`, `a1.cagr_base_negative`,
  `a1.cagr_below_threshold=<value>`).
- `canslim.strategy.canon_view._AGate` gains two fields:
  `max_negative_years_in_5y: int = 0`, `require_recent_high_year: bool = False`.
  Defaults preserve literal PR13 behaviour.
- `docs/canon-changes.md` — documents every active override with primary
  source citation. Adding a new override now requires a paired docs entry
  (enforced by `tests/test_config_overrides.py::test_additive_override_keys_documented`).

### Changed

- `canslim.config.load_canon()` shallow-merges `canon_overrides.yaml` on top
  of canon.yaml. Missing override file at default path -> pure canon (PR13
  behaviour preserved). Explicit `overrides_path=<missing>` -> raises.
- `canslim.strategy.gates.evaluate_a` routes A1 through
  `evaluate_a1_o_neill` when `canon.a.max_negative_years_in_5y > 0`.
  Otherwise the existing literal path (PR13) runs byte-identically.

### Active overrides at PR15

- `a1_max_negative_years_in_5y: 1`
- `a1_require_recent_high_year: true`

Source: O'Neill book, transcribed at
https://github.com/ssshah86/CAN-SLIM-screener. Cross-referenced with
AAII March 2026 article. See `docs/canon-changes.md` for full rationale.

### Out of scope (deferred)

- C2 acceleration soft mode (separate PR if needed).
- A1 CAGR threshold 25% -> 20% (separate PR if backtest still under-fires).
- Engine arch fix for IS/OOS unified run (warmup loss on OOS).

### CI

- 221 tests pass (204 prior + 17 new across
  `tests/test_a1_o_neill_exception.py` and `tests/test_config_overrides.py`).
- ruff + ruff format + mypy --strict green.
- canon.yaml is NOT modified.

## [Unreleased] — PR13.1: docstring fixes on PR13 (no code change)

Review feedback on the merged PR13: two docstrings drifted from the code.
Docstring-only patch, no runtime behaviour change.

### Fixed

- `patterns.detect_flat_base` docstring — wrote `[25, 50]` for the base
  length range. Code uses `FLAT_MAX_BARS = 35` (canon `max_weeks = 7`).
  Rewritten to reference the named constants + canon path so future canon
  changes update the docstring implicitly.
- `strategy` module docstring — listed canon `e1..e8` as the evaluation
  order. The runtime order inside `plan_exits` is
  `e1 -> e3 -> e2 -> e4 -> e5` (cheapest / highest-impact first). Split
  the docstring into two blocks: canonical numbering (kept) and runtime
  evaluation order (new). The `reason` string IDs still match canon
  numbering so downstream aggregation by reason prefix is unchanged.

## [Unreleased] — PR13: Phase 3 event-driven backtest engine

Delivers the full Phase 3 stack: PIT-correct fundamentals snapshot, M/C/A/N/S/L/I
gate evaluators, two production chart patterns (cup-with-handle + flat base) plus
three stubs, a bar-by-bar engine with universe-alive indexing, an Alpaca-aligned
cost model, IS / embargo / OOS split with warmup suppression, and a markdown GATE
report. **Source size is ~3700 LOC — above the 3000-LOC split threshold;** an
oversized atomic PR was chosen over a split per owner direction.

### Added

- `canslim.strategy.canon_view.CanonView` — typed read of `canon.yaml` so the
  strategy and backtest paths never reach into a raw `dict[str, Any]`. canon.yaml
  remains the single source of truth; any drift between the two is a bug in this
  module, not in the YAML (per owner's PR13 RETRACT).
- `canslim.data.fundamentals.as_of()` + `FundamentalsSnapshot` — PIT join across
  the four FMP endpoints with `pit_estimated=False > True` tiebreak.
  `quarterly_history()` and `annual_history()` helpers feed the C/A gates.
- `canslim.strategy.market_state` — M-gate: SPY 200-SMA + rolling 25-day
  Distribution Day count (canon `m_gate.*`). Engine consumes pre-computed columns
  and slices by `bar_date` in O(1).
- `canslim.strategy.rs_rating` — IBD weighted-return + cross-sectional percentile
  rank, weekly recompute on Fridays. Weights match canon `l1_weights`.
- `canslim.strategy.ad_rating` — IBD-style A/D ratio (up_vol / down_vol) over the
  rolling 50-day window, with `+10.0` sentinel for `down=0` so downstream math
  stays finite. Threshold from canon `i1_ad_min_ratio`.
- `canslim.strategy.patterns` — cup-with-handle and flat-base detectors per
  O'Neill canon + canon `n_gate.patterns.*` constraints; pivot = right-wall high
  + $0.10 (canon `n2_pivot_buffer_pct` is applied at gate-evaluation time).
  VCP / double-bottom / three-week-tight are stubs that log `pattern_stub_skipped`
  and never fire.
- `canslim.strategy.gates` — production C/A/N/S/L/I evaluators returning typed
  `GateResult` (name + passed + reason + value). Reason codes are stable strings
  so the audit report can aggregate failures.
- `canslim.strategy.portfolio` — `Position`, `ClosedTrade`, `Portfolio`,
  position-size and add-on-size helpers, blacklist cooldown after a hard stop.
- `canslim.strategy.strategy` — entry composer + add-on planner (canon
  `pyramiding.*`) + canon `e1..e5` exit hierarchy + regime-exit (e6) 3-session
  closeout. `e7` earnings blackout is deferred (no PIT earnings calendar).
- `canslim.backtest.cost` — commission + mcap-tiered slippage midpoint per side.
  Fills happen at the **next bar's open** (canon-aligned with the spec).
- `canslim.backtest.metrics` — Calmar, Sharpe, CAGR, MaxDD, trade win-rate.
  `BacktestMetrics` dataclass is the report payload.
- `canslim.backtest.data_prep` — SymbolBundle with universe-alive date set,
  rolling dollar-volume / shares / A/D columns precomputed once at engine init.
- `canslim.backtest.engine` — top-level event-driven loop; processes fills,
  marks open positions, handles M-gate transitions, plans exits/add-ons/entries.
- `canslim.backtest.engine_fills` + `engine_scan` — split out of `engine.py`
  to keep each module under the 400-LOC project soft limit. `engine_scan` walks
  cheap universe filters → RS lookup → pattern → fundamentals → full gates.
- `scripts/run_backtest.py` — CLI runner with IS / embargo / OOS split.
  Documents warmup_period (`WARMUP_TRADING_DAYS = 252`) and effective IS start
  (~`start + 252 trading bars`); trades inside the warmup window are suppressed
  so n_trades is not inflated by indicator-noise entries.
- `canslim._typing_helpers.to_float` / `to_int` — small wrappers for the polars
  `.item()` Union dance, keeping mypy --strict happy without sprinkling casts.

### Constraints honoured

- canon.yaml unchanged. All numeric thresholds (RS=85 entry, DD≥6 downtrend,
  position=15%, slippage tiered, commission $0.0005/share) come from canon
  via `CanonView`. A later canon-change PR can adjust thresholds without
  touching strategy code.
- Universe numeric filters (canon `universe.*`) applied PIT in the engine on
  each bar via `passes_universe_numeric`. `min_market_cap_usd` is an honest
  gap: we lack PIT mcap in the FMP Starter cache; `min_avg_daily_dollar_volume_50d_usd`
  serves as a coarse proxy.
- Effective IS signal start ≈ `is_start + 252 trading bars`. Entries before
  that are blocked at the engine level (warmup suppression).
- bar_date column name verified on disk as `bar_date` (per owner SPY confirmation).

### Deferred to follow-up PRs (non-blocking)

- Universe deduplication (Issue A, 68 duplicate symbols).
- ETF leak through `is_etf=False` profiles (Issue B).
- canon.yaml 107 → 84 parameter reconciliation (PR11 interstitial).
- VCP / double-bottom / three-week-tight pattern implementations.
- Earnings calendar PIT integration so `e7_earnings_blackout_exit_days` fires.
- Sector-rank signal (`l3_gics_top_sectors`); `EntryContext.sector_top_ranked`
  is currently `None`-passed at the engine layer.
- `canon.yaml` typos: missing `e6_*` key between `e5_*` and `e7_*`; `i_gate.i2`
  honest gap. Flagged for cleanup, not changed in PR13.

### CI

- ruff check + ruff format --check + mypy --strict + pytest all green locally.
- 204 tests pass (89 of them new in `tests/test_pr13_*.py`).
- `tests/test_smoke.py` trimmed: old stub-signature gate tests removed; the
  new typed `EntryContext`-based gates have dedicated coverage.

## [Unreleased] — PR12.1: FMP Starter endpoint matrix (hotfix on PR12)

VPS smoke against the merged PR12 surfaced HTTP 402 (`Premium Query
Parameter`) on `/key-metrics?period=quarter` and `/ratios?period=quarter`
under the FMP Starter $29/mo plan. PR12 had assumed quarter availability
for those endpoints — my spec error, I should have curl-verified the
endpoint matrix against the actual plan before shipping. Hotfix:

### Fixed

- `FundamentalsEndpoint` enum trimmed to the Starter-available set:
  `INCOME_QUARTER`, `INCOME_ANNUAL`, `KEY_METRICS_ANNUAL`,
  `RATIOS_ANNUAL`. The `KEY_METRICS_QUARTER` and `RATIOS_QUARTER`
  members are gone. No `__all__` consumers outside
  `scripts/sync_fundamentals.py` and the cache tests, so no
  downstream churn.
- `_period_type_for` now reads from an explicit
  `_PERIOD_TYPE_BY_ENDPOINT` map so future endpoints can't silently
  inherit the wrong default.
- `scripts/sync_fundamentals.py` rewritten around a tuple
  `ENDPOINT_PLAN: ((endpoint, fetcher), ...)`. Each endpoint runs through
  `_sync_one_endpoint` with its own try/except. **A failure on one
  endpoint can no longer abort the others for the same symbol.** This
  was a regression risk under PR12's flat `_sync_one_symbol` body where
  the four endpoint calls shared one try/except.
- Summary log now distinguishes `n_symbols_fully_ok`,
  `n_symbols_partial` (some endpoints succeeded, some failed), and
  `n_symbols_fully_failed`. Per-endpoint error counts go into
  `endpoint_error_counts`. Exit code 0 iff `n_symbols_fully_failed == 0`.

### Added

- `tests/test_sync_fundamentals_isolation.py` — pytest-httpx mock that
  returns 402 on one endpoint and 200 on three others; asserts the
  cache has rows for the three good endpoints, empty for the failing
  one, and the `errors` dict carries the 402 reason.
- `tests/test_fundamentals_cache.py` additions:
  - `test_metrics_annual_roundtrip` and `test_ratios_annual_roundtrip`
    replacing the now-deleted quarter variants.
  - `test_endpoint_enum_starter_inventory_only` — explicit guard against
    accidentally re-adding the 402-prone quarter members.

### Unchanged

- PIT contract: every row stores `acceptedDate`, falls back to
  `period_end + 45 days` with `pit_estimated=True` when FMP omits it.
- Restatement preservation contract: dedup key keeps both rows; PR13
  `fundamentals.as_of` does the latest-accepted lookup and tiebreaks
  `pit_estimated=False` over `True`.
- `FMPClient.key_metrics_annual` / `ratios_annual` thin wrappers (which
  PR12 added) are now the canonical call path from `sync_fundamentals`.
- VPS state: existing `data/fundamentals/{income_quarter,income_annual}`
  parquet files remain valid. Re-running `sync_fundamentals` after the
  hotfix populates the two new `*_annual` directories and skips any
  rebuild of the income endpoints.

### Not in scope

- `key-metrics-ttm` and `ratios-ttm` (snapshot endpoints, also free on
  Starter) are useful for live forward gates in Phase 5 but are not
  PIT-history and therefore not for backtest. Separate PR when live
  trading lands.
- FMP plan upgrade. Defer until PR13 baseline data tells us whether the
  missing quarterly margin signal materially hurts Calmar.

### GATE for this hotfix

1. VPS smoke on 10 symbols: `n_err_fully=0`, 4 endpoint directories
   populate.
2. Full sync 5748 symbols: ≥95% of symbols with ≥4 quarters of
   non-estimated `acceptedDate` in `income_quarter` (the same metric as
   PR12 since quarterly income is unchanged).

### Local validation

- `ruff check` + `ruff format --check`: clean
- `mypy --strict`: 55 source files, no issues
- `pytest`: 164 passed (+3 vs PR12), coverage 90.78%

## [pr12] — PR12: sync_fundamentals + per-endpoint cache

Fourth of five PRs along the Phase 3 critical path. Adds the data layer
for C/A/I gates: income statements, key-metrics, ratios cached per
symbol per endpoint with PIT-correct `acceptedDate` anchoring. Earnings
calendar fetcher remains the PR2 bulk implementation; per-symbol
forward fetch is deferred to Phase 5 by design.

### Added

- `canslim.data.fundamentals_cache` — new module implementing the
  per-endpoint parquet cache:
  - `FundamentalsEndpoint` enum (income_quarter, income_annual,
    key_metrics_quarter, ratios_quarter).
  - Schema columns for income + metrics tables, common headers
    (`symbol`, `period_end`, `period_type`, `accepted_date`,
    `pit_estimated`, `source_endpoint`, `fetched_at`).
  - `income_to_rows` / `metrics_to_rows` + `_rows_to_frame` helpers.
  - `load`, `write`, `merge`, `sync_endpoint_frame` (full-history fetch
    + union/dedup on (symbol, period_end, period_type, accepted_date),
    keeping the latest `fetched_at` within a dedup key).
  - PIT fallback constant `PIT_FALLBACK_DAYS = 45` for rows where FMP
    omits `acceptedDate`. Erring late is correct because the
    alternative is look-ahead.
- `FMPClient.key_metrics(period=Period)` and `FMPClient.ratios(period=Period)`
  generalising the previous `_annual`-only helpers. `key_metrics_annual`
  and `ratios_annual` remain as backward-compat thin wrappers; existing
  callers (universe build, gates) unchanged.
- `KeyMetric` dataclass widened to carry quarterly fields: `accepted_date`,
  `debt_to_equity`, `current_ratio`, `gross_profit_margin`,
  `operating_profit_margin`, `net_profit_margin`, `return_on_assets`.
  `_parse_key_metric` reads both naming variants observed in FMP
  responses (e.g. `roe` / `returnOnEquity`).
- `scripts/sync_fundamentals.py` — new CLI mirroring `sync_bars`:
  `--symbols-file`, `--cache-dir`, `--concurrency`, `--progress-every`.
  Per-symbol task isolation, full-history fetch per endpoint, structured
  progress logs via `_log_progress`. Reads `FMP_API_KEY`,
  `FMP_RATE_PER_SEC` (default 4), `FMP_BURST` (default 8).
- Tests:
  - `tests/test_fundamentals_cache.py` (9 cases): schema roundtrip
    income/annual/metrics, PIT fallback computes `period_end + 45 days`
    when acceptedDate is None, idempotent re-sync (no growth on identical
    fetch), **restatement dedup preserves both rows** (the contract you
    asked me to commit to explicitly), latest-fetched wins within a
    dedup key, empty-existing / empty-new merge paths.
  - `tests/test_fmp_quarter_endpoints.py` (3 cases): quarterly
    `key_metrics` parses `acceptedDate` and all fields; quarterly
    `ratios` parses alternate field names; legacy `_annual` wrappers
    keep working unchanged.

### Design points (per agreed PR plan)

- **Per-endpoint storage**, not denormalised. Each endpoint keeps its
  own `acceptedDate`. Collapsing into one row would either silently
  pick the slowest PIT timestamp (look-ahead) or grow per-column
  timestamps (filter mistakes creep in). Joins move into the PR13
  backtest engine as lazy `pl.scan_parquet` per endpoint.
- **Restatements as separate rows.** Dedup key is
  `(symbol, period_end, period_type, accepted_date)`. PR13
  `fundamentals.as_of` will do the latest-accepted lookup at query
  time and tiebreak `pit_estimated=False` over `True` when both rows
  are eligible at the same `bar_date`.
- **Earnings calendar deferred.** Bulk historical calendar already in
  `data/earnings.py` (PR2). Per-symbol forward fetch belongs to Phase 5
  live trading; snapshot-in-time `next_earnings_date` baked into
  fundamentals parquet would have been stale by the time we read it.

### Local validation

- `ruff check` + `ruff format --check`: clean
- `mypy --strict`: 54 source files, no issues
- `pytest`: 161 passed (+12 new), coverage 89.54% on Phase 2 core

### After merge — owner action

```bash
python -m scripts.sync_fundamentals \
    --symbols-file <derived from universe.parquet> \
    --cache-dir data \
    --progress-every 250
```

Expected: ~5748 symbols × 4 endpoints ≈ 75 minutes on FMP Starter
(4 req/sec, burst 8). Progress log every 250 completed symbols carries
`n_done`, `n_total`, `n_err`, `elapsed_s`, `rate_per_sec`, `eta_s`.

GATE for PR12: ≥95% of symbols should have ≥4 quarters with non-estimated
`acceptedDate` in `income_quarter`. The bulk run produces the data;
verification is a one-liner you can run against the parquet directory.

### Deliberately deferred to PR13

- `fundamentals.as_of(symbol, bar_date) -> dict[str, float | None]`
  helper that joins the four endpoints at query time. Belongs to the
  backtest engine PR because that's the only caller.

## [pr10] — PR10: Operability + Alpaca feed (closes #5, #7)

Second of five PRs along the Phase 3 critical path. Non-blocking for the
backtest itself, but ships before the Phase 5 paper-trading scaffolding
lands so that operational scripts behave well on a fresh VPS shell.

### Fixed

- **Issue #7 / Bug 10:** `feed="sip"` is no longer hardcoded in the Alpaca
  bars request. The feed is a field on `AlpacaCredentials.data_feed`
  (typed `Literal["sip", "iex"]`), defaulting to `"sip"`. Scripts resolve
  it from `ALPACA_DATA_FEED` env. New constants `DATA_FEED_SIP`,
  `DATA_FEED_IEX`, `DATA_FEED_DEFAULT`.
- **Issue #7 / Bug 10 (friendly 403):** when SIP returns 403 with
  `"subscription does not permit"` body, `AlpacaClient.get_daily_bars_page`
  now raises `HTTPClientError` with an actionable hint pointing to
  `ALPACA_DATA_FEED=iex`, moving `--end` back one day, or Algo Trader Plus.
- **Issue #5 / Bug 5 (progress):** `sync_bars` rewritten from
  `asyncio.gather` to `as_completed` and now emits a progress log every
  N completed symbols (`--progress-every`, default 500). `build_universe`
  upgraded so its existing profile-progress log carries the same fields.
  Both logs include `n_done`, `n_total`, `n_err`, `elapsed_s`,
  `rate_per_sec`, `eta_s` — the operator sees throughput and ETA without
  shelling into the VPS to inspect process state.

### Added

- `scripts/_bootstrap.compute_progress(...)` — pure function returning the
  six progress fields from a monotonic-clock start. Used by both scripts.
- `scripts/_bootstrap._log_progress(...)` — thin wrapper that emits a
  structlog line with the computed fields.
- `tests/test_progress.py` — 5 cases: basic rate+ETA, zero elapsed,
  n_done==n_total, overcount cap, negative-elapsed defense (clock skew).
- `tests/test_alpaca_client.py` additions: `feed=iex` is forwarded in URL
  params; SIP 403 surfaces the actionable error message.
- `.env.example`: documents `ALPACA_DATA_FEED=sip` with the trade-offs.

### Changed

- `sync_bars --end` defaulting to today now logs a `feed_advisory` warning
  when `data_feed=sip` so VPS operators see the SIP-on-recent-bars
  limitation up front rather than via 6023 simultaneous 403s.
- `--progress-every` CLI flag on both `sync_bars` and `build_universe`
  (default 500). Equal cadence keeps logs uniform between the two scripts.

### Local validation

- `ruff check` + `ruff format --check`: clean
- `mypy --strict`: 51 source files, no issues
- `pytest`: 149 passed (+7 new), coverage 89.08%

### Deliberately deferred

- Auto-fallback from SIP to IEX for the last 1-2 days when SIP returns 403
  was listed as a nice-to-have in issue #7. NOT implemented: mixing SIP
  bars (consolidated, all-exchange volume) and IEX bars (~5-10% of SIP
  volume) in one parquet would silently distort RS/AD/breakout-volume
  signals downstream. Explicit operator choice via `ALPACA_DATA_FEED` is
  safer; we can revisit when paper trading needs same-day bars (Phase 5).

## [pr9] — PR9: Universe data integrity (closes #6, #8)

Post-GATE clean-up before Phase 3 backtest can run on clean data.

### Fixed

- **Issue #8 / Bug 11:** `AlpacaClient.list_assets` now strips the
  `_DELISTED` / `_DEFUNCT` / `_SUSPENDED` suffix that Alpaca attaches to
  delisted ticker rows. Without this we lose ~63 survivorship rows and
  `sync_bars` 400-fails on each tagged symbol. Exposed as
  `canslim.data.alpaca_client.normalise_alpaca_symbol` (idempotent on
  clean symbols) so other call sites can reuse the same rule.
- **Issue #6 / Bug 9 (CUSIP / CVR / ESC):** `classify_security` now hard-
  rejects symbols that contain digits (`0029900E0`, CUSIP fragments) or
  non-equity tokens (CVR / ESC / CNT / CCV / ESCR), and enforces a
  US-equity ticker shape `^[A-Z]{1,5}(?:[.-][A-Z])?$`. Six-plus-letter
  symbols and weird separators are rejected as `symbol.non_ticker_shape`.
  Name keyword list extended with `Contingent`, `Escrow`, `Holdback`,
  `Liquidation Trust`.
- **Issue #6 / Bug 9 (class shares profiles):** `FMPClient.profile` now
  transparently retries the dash variant (`BF-A`) when the canonical dotted
  form (`BF.A`) returns an empty payload. The returned `CompanyProfile`
  pins `symbol` back to the originally-requested form. Allowlist extended
  with CRD.A/B, GTN.A, UHAL.B, WSO.B, BIO.B, CWEN.A.
- **Drive-by (classifier readability):** `_symbol_is_junk` refactored to a
  `(predicate, reason)` table; cyclomatic count stays low as new junk
  signals get added.

### Added

- `tests/test_normalise_alpaca_symbol.py` — 8 cases covering tagged forms,
  idempotence, and clean-symbol pass-through.
- `tests/test_security_filter.py` additions: 10 CUSIP / CVR placeholder
  cases, name-keyword cases for Contingent / Escrow / Liquidation, 9
  class-share regression cases (BF.A / MOG.A / CRD.A / GTN.A / UHAL.B /
  WSO.B etc must stay common-stock), shape-rejection test.
- `tests/test_fmp_client.py` additions: three cases for the `.` -> `-`
  profile fallback (success path, both-empty fallthrough, no-dot no-retry).
- `tests/test_alpaca_client.py` addition: list_assets strips `_DELISTED`
  and `_DEFUNCT` suffixes (Bug 11 contract test).

### Local validation

- `ruff check` + `ruff format --check`: clean
- `mypy --strict`: 50 source files, no issues
- `pytest`: 141 passed (+38 new), coverage 88.70% on Phase 2 core

### After merge — owner action

1. Re-run `python -m scripts.build_universe --out data/universe/universe.parquet`.
   Expect ~6-8k universe rows, no CUSIP placeholders, +63 `_DELISTED`
   tickers restored, BF.A/MOG.A/etc now have FMP profiles populated.
2. Incremental `python -m scripts.sync_bars` to pull bars for the newly-
   visible delisted symbols.
3. `python -m scripts.verify_universe` — expected `n_truly_delisted ≈ 900`,
   GATE still PASS.

## [0.1.0+pr4] — Phase 2 GATE Fixes (Bugs 1-8 from issue #3 + owner notes)

Real-world Phase 2 GATE run on VPS revealed bugs not covered by sandbox
fixture tests. This PR fixes Bugs 1–4 + 6–8; the gap at #5 was not
assigned in the owner brief. Bug 7 is a structural redesign of the
universe pipeline.

### Fixed

- **Bug 1 (issue #3):** `AlpacaCredentials` now defaults to the paper trading
  endpoint per SPEC § Phase 2-5. Paper and live URLs are constants:
  `TRADING_BASE_PAPER`, `TRADING_BASE_LIVE`. Both `scripts/build_universe.py`
  and `scripts/sync_bars.py` read `ALPACA_TRADING_BASE` from env (defaults
  to paper) and log the resolved endpoint at startup.
- **Bug 2 (issue #3):** `scripts/_bootstrap.py` autoloads `.env` from the
  repo root and CWD. `python-dotenv==1.0.1` is now an explicit runtime
  dependency. Cron / systemd / fresh-shell runs no longer need
  `set -a; source .env`. Typed helpers `require_env`, `get_env_int`,
  `get_env_str` for clean failures.
- **Bug 3 (rate limiter):** `canslim._http` now has two distinct guards:
  `ConcurrencyLimiter` (semaphore, capped parallelism — the previous misnamed
  `RateLimiter`) and `TokenBucketRateLimiter` (real requests-per-second cap
  backed by `aiolimiter`). The FMP client stacks both; defaults track FMP
  Starter (4 req/sec, burst 8 ≈ 80% of the 300/min cap). Tunable via env
  `FMP_RATE_PER_SEC`, `FMP_BURST`. Alpaca client also gets a rate limit
  default (3 req/sec, burst 6). `RateLimiter` kept as a back-compat alias.
- **Bug 3 (Retry-After):** `request_with_retry` honours the `Retry-After`
  header on 429 (parsed as seconds, capped at 120s) before tenacity's
  exponential backoff. Falls back to jittered backoff when the header is
  missing or malformed.
- **Bug 4 (failure isolation):** `build_universe._fetch_profile_isolated`
  and `sync_bars._sync_one_isolated` wrap each per-symbol task in
  try/except, returning `(symbol, result, err)` tuples. Previously a single
  failing coroutine propagated out of `asyncio.as_completed`, exited the
  `async with` block, closed the underlying `httpx.AsyncClient`, and
  cascaded "client has been closed" on every other in-flight task.
- **Bug 6 (SPAC + junk filter):** New module
  `canslim.universe.security_filter` rejects SPAC units (AACQU, APXTU),
  warrants (X.W), rights (X.R), preferred shares (ACGLP, BAC-PA, X.PRB),
  depositary shares, debentures, and trusts. Three-layer detection:
  FMP `securityType` / `assetSubType` -> symbol pattern -> name keyword.
  Allow-list for legitimate class shares (BRK.A/B, BF.A/B, GEF.B, etc.).
  Wired into `apply_static_filters` when `canon.universe.exclude_spac=true`
  AND into `build_universe`'s pre-FMP symbol prefilter to save FMP credits.
- **Bug 7 (universe metric redesign):** `apply_static_filters` no longer
  drops symbols by `min_market_cap_usd`, `max_market_cap_usd`, or any other
  numeric predicate. Those filters were silently removing truly-delisted
  tickers, since FMP reports `marketCap = 0` for them after delisting.
  Numeric mcap / price / volume gating is now a PIT predicate in the
  backtest engine (Phase 3), computed daily from bars + fundamentals.
  New script `scripts/verify_universe.py` implements the correct Phase 2
  GATE: count symbols whose `last_bar_date < end_date - 30 days` against
  the bars cache; PASS at >= 500.
- **Bug 8 (empty profiles visibility):** `build_universe` logs sample
  symbols and error reasons for the 18% of FMP `profile()` calls that
  return empty / fail. This makes it actionable to decide whether the
  misses are junk or real.
- **Off-by-month in `pit_eligible` IPO seasoning:** the cutoff calculation
  `date(year - min_months//12, max(1, month - min_months%12), 1)` produced
  the wrong month on year-boundary subtractions (e.g. 2024-12 minus 12
  months yielded 2023-01 instead of 2023-12). Replaced with total-month
  arithmetic.

### Added

- `scripts/_bootstrap.py` — shared env loader for scripts.
- `scripts/verify_universe.py` — Phase 2 GATE checker.
- `canslim.universe.security_filter` — junk-security classifier with
  multi-signal detection + allow-list.
- `canslim._http.TokenBucketRateLimiter` and `ConcurrencyLimiter` — split
  the previous misnamed `RateLimiter` into the two distinct guards.
- Tests:
  - `tests/test_security_filter.py` — fixture cases for legitimate common
    stock + junk securities + edge cases. Three Hypothesis property tests
    (no false positives on short tickers, never reject class shares,
    always reject unit-suffix tickers).
  - `tests/test_http.py` — concurrency limiter cap, token-bucket sustained
    rate, zero-rate disabled fast path, `Retry-After` parsing (valid /
    missing / malformed / capped), retry exhaustion semantics.
  - `tests/test_universe.py` — new cases: SPAC unit rejection by symbol,
    preferred depositary rejection, mcap filter no longer drops symbols.

### Changed

- `pyproject.toml`: added `python-dotenv==1.0.1`, `aiolimiter==1.2.1` to
  runtime deps. Coverage scope tightened via `omit` on Phase 3+ stub
  modules (cleaner output, no spurious "module not imported" warnings).
- `.env.example`: documents `ALPACA_TRADING_BASE`, `FMP_RATE_PER_SEC`,
  `FMP_BURST`.
- `README.md`: new sections on universe build vs PIT predicates, junk
  security classifier, rate limiting + retries, updated bootstrap script
  examples including `verify_universe`.

### Local validation

- `ruff check`: clean
- `ruff format --check`: 54 files already formatted
- `mypy --strict`: 49 source files, no issues
- `pytest`: 103 passed, coverage 87.80% on core (Phase 2 GATE >= 75%)

### Phase 2 GATE (re-attempt)

- [x] Bugs 1, 2, 3, 4, 6, 7, 8 fixed and tested
- [ ] Owner re-runs `build_universe` on VPS (should now hit ~6–8k common
      stock candidates, no SPAC junk).
- [ ] Owner runs `sync_bars` against the new universe.
- [ ] Owner runs `verify_universe` — PASS at `n_truly_delisted >= 500`.

### Follow-ups (not in this PR per owner directive)

- Reconciliation of `canon.yaml` 107 vs SPEC's stated 84 parameters: open
  as a separate `canon-change/` PR after this merges, since it is a
  content change rather than refactor.

## [0.1.0+phase-2] — Phase 2 Data Layer + Universe

### Added
- `canslim._http` — shared retry/rate-limit primitives (tenacity + httpx).
  Exponential backoff on 429 and 5xx; `HTTPClientError` for non-retryable 4xx.
- `canslim.data.alpaca_client.AlpacaClient` — async REST client with:
  - `list_assets(status)` and `list_all_assets()` (merges active + inactive
    with dedup); survivorship-free baseline.
  - `get_daily_bars{_page}(symbol, start, end, adjustment='split')` with
    pagination, 404 -> empty, configurable concurrency cap.
  - `derive_last_bar_date(...)` to compute each inactive asset's effective
    delisting date from its last OHLCV bar.
- `canslim.data.fmp_client.FMPClient` — async `/stable` client:
  - `income_statement(symbol, period='quarter'|'annual')` returning rows
    sorted ascending by `acceptedDate` (the PIT anchor).
  - `key_metrics_annual` + `ratios_annual` fallback merged in
    `annual_roe_series` per SPEC § A-gate a3.
  - `earnings_calendar(start, end)` with auto-batching into ~3-month windows.
  - `profile(symbol)` returning `CompanyProfile` (marketCap, sector,
    industry, ipoDate, isEtf, isAdr).
- `canslim.data.bars` — parquet cache (polars):
  `load_bars`, `write_bars`, `merge_bars`, `last_cached_date`,
  `bars_to_frame`. PIT slicing via `end=` parameter.
- `canslim.data.fundamentals` — PIT accessors **anchored by `acceptedDate`**
  (v1 lesson): `quarterly_eps_yoy`, `quarterly_yoy_acceleration`,
  `annual_eps_cagr_3y`, `ttm_eps_yoy`, `latest_roe`.
- `canslim.data.earnings` — earnings calendar parquet + `next_earnings_after`,
  `in_blackout`.
- `canslim.universe.builder` — `enrich`, `apply_static_filters`,
  `pit_eligible`, `save_universe`, `load_universe`. ETF/REIT/SPAC exclusion,
  exchange/asset-class filtering, market-cap range, IPO seasoning.
- Scripts:
  - `scripts/sync_bars.py` — incremental bars sync from env credentials.
  - `scripts/build_universe.py` — end-to-end universe build pipeline; logs a
    warning if `n_inactive < 500` (Phase 2 GATE).
- Tests (57 total):
  - `test_fundamentals_pit.py` — fixture-based PIT correctness +
    **Hypothesis property tests** (`no-future-leak` invariants on
    quarterly YoY, TTM YoY, annual CAGR; 200+ random examples per property).
  - `test_bars_cache.py` — roundtrip, PIT slicing, merge dedup.
  - `test_alpaca_client.py` — pytest-httpx mocks for assets, pagination,
    404, auth failures, `derive_last_bar_date`.
  - `test_fmp_client.py` — pytest-httpx mocks for income statement
    parsing, ROE fallback, calendar batching, profile.
  - `test_universe.py` — enrich + static filters + survivorship-free PIT
    eligibility + IPO seasoning + parquet roundtrip.
  - `test_earnings.py` — calendar PIT semantics, blackout window, parquet I/O.

### Changed
- `pyproject.toml`: added `hypothesis`, `pytest-httpx`, `freezegun` dev deps.
- Coverage gate raised to 75% on the Phase 2 core scope
  (`canslim.data`, `canslim.universe`, `canslim._http`, `canslim.config`,
  `canslim.portfolio.sizing`). Phase 3+ stubs deliberately excluded until
  they ship. Current: **86%**.

### Phase 2 GATE checklist
- [x] Alpaca client (assets active+inactive, bars w/ pagination, retries).
- [x] FMP `/stable` client (income, key-metrics + ratios fallback, calendar,
      profile).
- [x] Bars parquet cache with PIT slicing.
- [x] PIT accessors anchored by `acceptedDate`.
- [x] Survivorship-free universe with derived last-bar-date.
- [x] Hypothesis property tests for no-future-leak invariants.
- [x] Coverage >= 75% on core.
- [x] `ruff` + `ruff format` + `mypy --strict` + `pytest` green locally.
- [ ] Owner runs `scripts/build_universe.py` on VPS and confirms
      `n_inactive >= 500` (the only step that needs live FMP/Alpaca creds).

## [0.1.0] — Phase 1 Skeleton

### Added
- Monorepo skeleton per SPEC: `src/canslim/{data,universe,strategy,backtest,portfolio,live,tg,audit}`.
- `config/canon.yaml` with full set of canonical parameters (book values).
- `config/local.yaml.example` and `.env.example` templates.
- `pyproject.toml` with pinned runtime + dev dependencies (uv-managed).
- Ruff (lint + format) and mypy `--strict` configuration.
- pytest scaffolding with smoke tests covering: package import, canon YAML load,
  gate stub signatures, position sizing helper, Calmar helper.
- `infra/Dockerfile` (multi-stage, non-root, uv-based) and
  `infra/docker-compose.yml` (app + postgres + redis with healthchecks).
- `.github/workflows/ci.yml` — ruff + format + mypy strict + pytest on push/PR.
- Stub modules for all SPEC components with typed signatures and
  `NotImplementedError`/`False` returns. No business logic.
- `SPEC.md` checked in as the source of truth.
- `README.md` with roadmap + status tracker.

### Notes
- Branch protection on `main` is not enforced server-side: GitHub free tier
  does not support branch protection or rulesets on private personal repos.
  PR-only discipline is enforced by process between owner and agent.
- canon.yaml currently lists 107 fields; SPEC says 84. Extras are pattern
  sub-fields and rating thresholds expanded for clarity. To be reconciled
  with owner before Phase 2.
- Package layout uses `src/canslim/strategy/` instead of SPEC's
  `src/canslim/canslim/` to avoid double-nested package paths. Same modules,
  cleaner imports. To be confirmed by owner in this PR review.

### Phase 1 GATE
- CI green (ruff + format + mypy strict + pytest).
- Repo structure matches SPEC (with two flagged deviations above).
- Owner merges this PR -> Phase 1 done.
