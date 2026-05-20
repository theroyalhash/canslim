# Canon Changelog

History of canon-change PRs. Per ЗАКОН 2, `config/canon.yaml` is
IMMUTABLE in feature PRs. Every change to a canonical value or new
canon parameter ships in a dedicated `canon-change/...` PR with
explicit owner approval, and gets one entry here.

Each entry MUST include:

- the parameter(s) added or modified,
- the rationale (link probe artifacts where applicable),
- the new total parameter count,
- the approving owner and session/date.

## 2026-05-19 — PR32a: armed-setup parameters

- `n_gate.setup_window_days: 10` — number of trading bars to watch for
  a breakout after a pattern arms a setup. Consumed by the Armed Setup
  Watchdog (PR32b) to bound the setup state machine. Default 10
  chosen from the Phase 4 N-split probe (3 bull dates, 16 watched
  symbols on 2023-11-15): median bars-to-pivot ≈ 5, P90 ≈ 12. 10
  trading days (~2 weeks) is long enough to catch genuine breakouts
  and short enough to drop stale setups before the chart shape decays.
- `n_gate.setup_invalidation_pct: 0.08` — if today's close drops more
  than 8% below the armed pivot, the setup is invalidated. Flat (not
  per-pattern) — sits between cup-with-handle `max_handle_depth`
  (0.12) and flat-base `max_depth` (0.15), erring conservative to
  drop setups whose underlying pattern is breaking down. Aligns with
  O'Neil's "stop loss at 7–8% below entry" heuristic.

**Both params can be tuned via `canon_overrides.yaml` once PR32b
lands**; the defaults are starting points, not strategy commitments.

- Param count: **84 → 86**.
- Owner approval: theroyalhash, session 2026-05-19.
- Blocks: PR32b (`feature/pr32-armed-setup-watchdog`).

## 2026-05-20 — PR32c: armed-setup window relax

Empirical relax of the PR32a defaults after the first owner-side A4
acceptance run on `runs/phase4_pr32_a4/` (PR32b engine, A4 kitchen-sink
overrides). The run produced 95 trades total / 16 OOS (DoD #6 gate:
200/50), with the armed funnel breaking down as follows:

| Window | armed_new | fired | expired | invalidated | fire-rate |
|--------|----------:|------:|--------:|------------:|----------:|
| IS     |       880 |   101 |     403 |         303 |     11.5% |
| OOS    |       283 |    20 |     128 |         109 |      7.1% |
| total  |     1,163 |   121 |     531 |         412 |     10.4% |

45.6% of armed setups expired before reaching breakout, and 35.4% were
invalidated by an 8% drift. Both numbers say the original windows were
too tight to express the strategy on real data. PR32c relaxes them:

- `n_gate.setup_window_days: 10 -> 20` — doubles the watch horizon
  from ~2 weeks to ~4 weeks. The PR32a default of 10 was set from the
  N-split probe (median bars-to-pivot ≈ 5, P90 ≈ 12) on three bull
  dates with 16 watched symbols, which under-represented post-COVID
  noise. The acceptance run shows that on the full universe and full
  Variant B IS, 45% of arms time out before firing. 20 trading bars
  is the next natural plateau (one month, encompassing one earnings
  blackout cycle without doubling the stale-pivot risk).
- `n_gate.setup_invalidation_pct: 0.08 -> 0.15` — widens the drift
  tolerance from 8% to 15%. 8% was chosen to align with O'Neil's
  7-8% stop-loss heuristic, but that heuristic governs **post-entry**
  risk; the watchdog operates **pre-entry**, where a 7-8% pullback is
  normal handle behaviour and not a pattern break. 15% sits at the
  flat-base `max_depth` (already canonical) and produces a strictly
  more permissive invalidation than entry-stop logic — consistent
  with the asymmetry between watching for a breakout and managing an
  open position.

Expected first-order effects on the next A4 run:

- Lower `expired_armed` (window doubling → ~25% expiry rate).
- Lower `invalidated_armed` (drift loosening by 1.875× → ~15-20%).
- Higher `fired_armed` (carry-over of the above two).
- Higher `n_trades_total` (estimated 250-300 range, around the count
  half of the DoD #6 gate).

**Out of scope**: trade quality, Calmar, exit logic, sizing. The A4
run closed at -3.2% IS and -2.2% OOS even on 95 trades — average
per-trade PnL is negative. That is a separate problem (M-gate at fire,
exit-cascade tuning, or post-COVID universe contamination) and will be
addressed in a follow-up after PR32c is measured.

- Param count: **86 → 86** (no new keys, value-only change).
- Owner approval: theroyalhash, session 2026-05-20.
- Baseline artifact: `runs/phase4_pr32_a4/report.md` on VPS (PR32b
  HEAD `130921383e5f20e83d3f93ccbe9d9b51c4782df2`).

**Validated 2026-05-20 — FAIL.** Acceptance run on VPS
(`runs/phase4_pr32c_a4/report.md`, PR32c HEAD
`a6cb620575f6e6135ec509d971d2690dc4600f6a`) produced 100 trades total
/ 17 OOS / equity OOS -3.93% — essentially indistinguishable from
PR32b baseline (95 / 16 / -2.18%) and a regression on equity. Reverted
by PR32d.

## 2026-05-20 — PR32d: revert PR32c (armed-setup window relax)

First empirical revert under the canon-change SOP
(`docs/canon_change_lifecycle.md`). PR32c relaxed
`setup_window_days: 10 → 20` and `setup_invalidation_pct: 0.08 → 0.15`
on the hypothesis that the original PR32a defaults were too tight to
express the strategy on real data. The acceptance run on VPS
(`runs/phase4_pr32c_a4/`) refuted that hypothesis on the metrics that
matter:

| Metric             | PR32b baseline | PR32c (relaxed) | Δ |
|--------------------|---------------:|----------------:|--:|
| n_trades_total     |             95 |             100 | +5 |
| n_trades_OOS       |             16 |              17 | +1 |
| equity_OOS final   |     $94,610.93 |      $93,139.00 | **-$1,471** |
| Calmar_OOS         |         -0.437 |          -0.468 | **worse** |
| armed_new total    |          1,163 |             770 | **-393 (-34%)** |
| fired_armed total  |            121 |             120 | -1 |
| expire-rate        |          45.6% |           56.8% | **+11.2pp** |
| invalidate-rate    |          35.4% |           13.4% | -22pp |
| fire-rate          |          10.4% |           15.6% | +5.2pp |

Diagnostic: relaxing the watchdog parameters did the mechanical thing
(invalidations fell as drift threshold widened, fire-rate rose as
fewer setups died early), but **failed to increase the trade count
because `armed_new` itself dropped 34%**. The widened window holds a
symbol in the `armed_setups` dict longer, blocking re-arm attempts on
the same symbol — a hidden cooldown effect not anticipated in PR32c’s
design. Net upstream supply of armed setups went DOWN, exactly
cancelling the downstream conversion improvement.

Second-order reading: the PR32c failure says the bottleneck is **not**
in watchdog parameters. The real ceiling sits upstream of the
watchdog (in `arm_buffer` capture rules in `engine_scan.py`, or in
the C/A gate funnel which still rejects ~90% of candidates even on
the A4 kitchen-sink override). Those are separate work streams,
tracked as Phase 4.x probes; this revert simply restores the canon to
the state under which PR32b was first measured.

Changes (canon-only):

- `n_gate.setup_window_days: 20 → 10` — restores PR32a default.
- `n_gate.setup_invalidation_pct: 0.15 → 0.08` — restores PR32a default.

The forward (PR32c) and revert (PR32d) entries both stay in this log
— append-only history per the SOP. The PR32c entry above is annotated
with its `**Validated ... FAIL.**` line.

- Param count: **86 → 86** (no new keys, value-only revert).
- Owner approval: theroyalhash, session 2026-05-20.
- Failed-run artifact: `runs/phase4_pr32c_a4/report.md` on VPS
  (PR32c HEAD `a6cb620575f6e6135ec509d971d2690dc4600f6a`).
- Restored baseline: `runs/phase4_pr32_a4/report.md` (PR32b HEAD
  `130921383e5f20e83d3f93ccbe9d9b51c4782df2`).
