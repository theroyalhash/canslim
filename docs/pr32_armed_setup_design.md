# PR32b — Armed Setup Watchdog: design write-up

**Module**: `src/canslim/backtest/armed_setups.py`
**Engine wiring**: `src/canslim/backtest/engine.py` (`_step` steps E2 + I.1–I.5)
**Canon params**: `n_gate.setup_window_days = 10`, `n_gate.setup_invalidation_pct = 0.08` (PR32a defaults; PR32c relax was empirically reverted by PR32d — see `docs/canon_changelog.md`)
**Owner**: theroyalhash
**Author**: agent <agent@perplexity.ai>

---

## 1. Why this exists

The Phase 4 N-split probe diagnosed a structural wall in the N-gate.
The pattern detectors (`detect_cup_with_handle`, `detect_flat_base`)
return a `PatternMatch` only when the chart still looks like a base or
cup-with-handle at `bar_date` — in practice that means
`close <= right_wall`. The N2 sub-gate fires when
`close > pivot * (1 + n2_pivot_buffer_pct)`. On a single bar these two
conditions are mutually exclusive: we cannot both *have* a pattern
today and *have broken out of it* today.

In numbers (A4 kitchen-sink IS 2020-01..2024-06, c1=0.15,
c2_accel=off, a1_cagr=0.15, a1_all_pos=off, a3_roe=0.10, rs_entry=80):

```
bars                  = 364
fail_gates            = 74_882
gate breakdown        : C=40.3%, A=49.4%, N=10.3%, S/L/I=0
n_trades              = 0
```

The N-split probe on three bull dates (2020-12-09, 2023-11-15,
2025-09-15) showed **70% of N-failures landed in n2** (close just
below pivot), not n1 (52-week distance). On 2023-11-15, 14 of 16
watched names sat within 3% of pivot, 9 within 2%: MSI -0.60%,
DECK -0.98%, PH -0.98%, LIN -1.02%, CMG -1.19%, URI -1.91%,
NVDA -2.34%. These were confirmed O'Neil leaders.

## 2. Choice of remediation

| Option | Verdict | Why |
|---|---|---|
| Extend pattern lookback (allow pattern N days back) | Architecturally wrong | "Pattern" stops describing current chart; pattern detection becomes time-non-local. |
| 1-bar lookahead (peek `close[t+1]`) | Insufficient + leaky | Probe: only 5/14 within 1%; introduces lookahead. |
| Limit-order queue (buy@pivot+ε good-till-N) | Risky + complex | Gap-up fills above pivot; conflicts with `fill_pending` next-bar-open. |
| Stateful pattern detector | Wrong layer | Pattern detector loses purity; harder to unit-test. |
| Relax N2 (e.g. close > pivot * 0.97) | Strategy regression | Buys things that have not broken out — defeats N-gate. Canon-violating. |
| **Armed Setup Watchdog** | **Chosen** | Preserves canon. Keeps detector pure. Decouples detect-day from fire-day via explicit state. Honors M-gate at fire time. Mirrors live execution (broker would also wait for breakout). |

## 3. State machine

```
                  scan_candidates returns N2-only fail
                  ─────────────────────────────────────►
                                                          ARMED
                                                          ─────
                                                  pivot, right_wall,
                                                  armed_on, expires_on,
                                                  invalidation_close
                                                          │
                ┌────────────────┬────────────────────────┼─────────────────────────┐
                │                │                        │                         │
        close > trigger    bar_date > expires_on   close ≤ invalidation_close   sym becomes
        AND S pass               (passive)              (passive)                held / delisted
        AND I pass                                                                (passive,
        AND not held                                                              silent drop)
        AND not blacklisted
                │                │                        │
                ▼                ▼                        ▼
              FIRE              EXPIRE                INVALIDATE
              ────              ──────                ──────────
        EntryOrder         counter +1            counter +1
        dict.pop           dict.pop              dict.pop
        fired_armed +=1    expired_armed +=1     invalidated_armed +=1
```

## 4. Transitions in detail

### 4.1 Arm — `arm_new_setups`

Input is the `arm_buffer` list filled by `scan_candidates`. For each
`(symbol, PatternMatch)` we skip when any of these holds:

- symbol already in `state_armed_setups` (no re-arm; preserve original pivot)
- symbol in `portfolio.positions`
- symbol blacklisted on this bar
- `pattern.pivot <= 0` (defensive; should not happen from the cascade)

Otherwise we insert an `ArmedSetup` with:

- `pivot`, `right_wall`, `pattern` frozen from the captured `PatternMatch`
- `armed_on = bar_date`
- `expires_on = trading_dates[min(date_index[bar_date] + setup_window_days, len(trading_dates) - 1)]`
- `invalidation_close = pivot * (1 - setup_invalidation_pct)`

Expiry is computed in **trading bars**, never calendar days, so a long
weekend or holiday week does not eat into the window.

### 4.2 Passive cleanup — `process_armed_setups_passive`

Runs every bar **after warmup**, including bars where the M-gate is
closed. Order of checks per setup:

1. `bar_date > armed.expires_on` → drop, `expired_armed += 1`. Checked
   first so an already-stale setup never bumps the invalidation counter.
2. Symbol missing from `bundles` or not in `alive_dates` → silent drop.
3. Symbol now in `portfolio.positions` → silent drop. (Defensive: an
   add-on or manual mark could have created the position out of band.)
4. `close_today <= invalidation_close` → drop, `invalidated_armed += 1`.

Never emits orders.

### 4.3 Active fire — `process_armed_setups_fire`

Runs only when M-gate is open and the portfolio has capacity. For each
remaining setup:

- skip if held or blacklisted (defensive)
- skip if `bar_date > expires_on` (defensive; passive should have dropped it)
- skip if `close_today < pivot * (1 + canon.n.pivot_buffer_pct)`
- evaluate S-gate at today's bars → skip on fail
- evaluate I-gate at today's bars → skip on fail
- compute `target_shares = position_size_shares(...)` → skip when 0
- emit `EntryOrder(...)`, `del state_armed_setups[sym]`, `fired_armed += 1`

The emitted `EntryOrder` uses **the frozen pivot** so position sizing
operates on the geometry that armed the setup, not on today's close.

## 5. Why C / A / L are not re-evaluated at fire time

| Gate | Decision | Rationale |
|---|---|---|
| C — Current quarter | **skip** | Reads EPS quarterly. Stable across a 10-bar window. Re-running would only flip on rare quarter-boundary fire days; net signal-quality gain is dwarfed by the per-fire cost. |
| A — Annual | **skip** | Reads ROE / CAGR from fundamentals. Also stable across the window. Same cost/value argument. |
| L — Leader (RS) | **skip** | RS table is refreshed weekly. Symbol passed RS-entry at arm time. A brief drop within 10 bars is acceptable noise vs. paying a fresh RS query at every fire candidate. |
| M — Market | **enforced** | Fire step only runs when M-gate is open — same as the rest of the entry pipeline. |
| N — Near 52w high + breakout | **N1 redundant, N2 re-checked** | N1 was passed at arm time; geometry can drift but the 52w high check is implicit in the pivot itself. N2 *is* the breakout condition — checking `close > pivot * (1 + buffer)` is the fire trigger. |
| S — Volume | **enforced** | Volume is the breakout *confirmation*. Strategy intent requires it on the fire bar specifically. |
| I — A/D | **enforced** | Institutional sponsorship is bar-local; cheap to re-check; meaningful at the breakout moment. |

This is the design decision the brief flagged for explicit
documentation. It is intentionally not encoded in canon — it is a
fire-time policy that lives in `armed_setups.py`.

## 6. Bar-loop ordering (`_step`)

Existing letters A–I are preserved. PR32b inserts an
**E2 passive-cleanup** step right after warmup and rewrites step **I**
into five sub-steps:

```
A.  fill_pending                               (existing)
B.  mark-to-market                             (existing)
C.  M-gate snapshot                            (existing)
D.  equity_curve append                        (existing)
E.  warmup-gate return                         (existing)
E2. process_armed_setups_passive               (NEW — every post-warmup bar)
F.  plan_exits                                 (existing)
    if not regime_open_now: persist + return   (existing + audit-line guard)
G.  RS refresh                                 (existing)
H.  plan_addons                                (existing)
I.  if can_open:                               (existing top-level guard)
    I.1 process_armed_setups_fire              (NEW)
    I.2 scan_candidates(... arm_buffer)        (existing + new out-param)
    I.3 drop fired-via-scan from armed dict    (NEW — structural dedup)
    I.4 arm_new_setups                         (NEW)
    I.5 plan_entries + dedup_and_cap_entries   (existing + new merge step)
```

Key ordering rationale:

- **E2 every bar** so a 200-bar 2022 bear does not carry stale setups
  to the recovery.
- **I.1 before I.2** so older armed signals get capacity priority over
  fresh same-bar candidates.
- **I.3** because a symbol that fully passes gates in `scan_candidates`
  would otherwise have a stale armed entry; explicit pop keeps the dict
  a strict subset of "near-miss only".
- **I.4 after dedup** so we never arm a symbol that just fired today.
- **I.5 merge cap = `max_open_positions - n_open()`** so fired + scan
  combined respect portfolio capacity.

## 7. Audit signal

Every bar that ran the scan (or even just the passive cleanup, when it
touched the dict) appends a `scan_funnel bar=...` line with the new
`armed=(new=N fired=N expired=N invalidated=N)` block.

Window summary `scan_funnel_summary` carries the four totals separately:
`armed_new=...`, `fired_armed=...`, `expired_armed=...`,
`invalidated_armed=...`.

The PR31 token order is preserved verbatim — existing log consumers
keep working. PR32b only appends.

## 8. Open questions and resolved defaults

| Question | Default | Decision | Rationale |
|---|---|---|---|
| Persist `armed_setups` across walkforward windows? | no | **confirmed** | Embargo period exists to avoid signal leakage between IS / OOS. Carrying state across window boundaries would pollute the next window. |
| Emit per-arm audit lines? | no | **confirmed** | Aggregated counters in `scan_funnel` are enough; per-event would inflate audit logs 10×–100×. The funnel suffix is sufficient signal for the diagnostic gap PR31/32 were meant to close. |
| Cap `len(state.armed_setups)`? | no | **confirmed** | Natural cap is universe size × per-bar near-miss probability. Probe data suggests ~10–30 concurrent armed at peak. Add only if a future stress test shows runaway growth. |

## 9. Out of scope (deferred)

- Per-pattern `setup_window_days` / `setup_invalidation_pct` — current
  PR uses canon-level flat values. Per-pattern would require canon
  expansion that the PR32a brief explicitly chose to flatten.
- Multi-tier arming (e.g. distance-based priorities) — straight FIFO
  for now; trivial to add if A4-rerun diagnostics suggest it.
- Live-trading mirror of the watchdog — the strategy doc still says
  "scan + immediate fire". Live mirror will need its own PR with
  broker-state coordination.

## 10. Acceptance gate (DoD #6)

Out-of-sandbox: owner runs A4 kitchen-sink IS+OOS on VPS with PR32b
merged. Required `n_trades_OOS ≥ 50` and `n_trades_total ≥ 200`.
PR is **not closed** until those numbers come back. If FAIL → open
PR32c with diagnostic update, **not** a revert.

Save funnel diff (PR31 vs PR32) in
`runs/phase4_pr32_a4/funnel_diff.md` after the run. Compare:

```
fail_gates:        74882 (PR31) → ?  (PR32)
gate_breakdown:    C=40.3% A=49.4% N=10.3% S=0 L=0 I=0  →  ?
armed_new total:                 N/A → ?
fired_armed total:               N/A → ?
n_trades total:                  0   → ?
n_trades OOS:                    0   → ?
```
