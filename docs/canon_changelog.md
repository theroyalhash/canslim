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
