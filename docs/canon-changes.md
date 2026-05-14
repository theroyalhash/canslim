# Canon Overrides — Operational Deviations from O'Neill Literal

This file documents all active overrides in `config/canon_overrides.yaml`.
Each override MUST cite a primary source.

`config/canon.yaml` remains immutable across feature PRs — it is the literal
"north star" representation of the O'Neill canon. Operational changes live
exclusively in this override mechanism so the literal canon stays a clean
reference point for audit and diff.

## Mechanism

- `canslim.config.load_canon()` loads `canon.yaml` then shallow-merges any
  fields present in `canon_overrides.yaml` on top. Overrides win.
- `canslim.config.load_canon_pure()` returns canon.yaml only (no overrides).
  Tooling and diff displays should use this.
- Override keys are validated: any key that is not in `canon.yaml` AND not
  in `canslim.config._ADDITIVE_OVERRIDE_KEYS` raises `ValueError` at load
  time. Type mismatches also fail loud.
- Adding a new additive override (a key that does not exist in canon.yaml)
  requires extending `_ADDITIVE_OVERRIDE_KEYS`, extending `CanonView` to
  consume it, AND adding an entry below.

## Active Overrides

### 1. `a1_max_negative_years_in_5y: 1` + `a1_require_recent_high_year: true`

**Replaces:** Literal 3-year all-positive enforcement
(`a1_require_all_positive=true` over the trailing 3 fiscal years).

**Effect:** Permits ONE negative year in the trailing 5-year EPS window IF
the most recent fiscal year EPS is at a new high relative to the prior four
years. CAGR over the trailing 3 years (4 annual data points, 3 spans) is
still enforced against `a1_min_eps_cagr_3y` (canon 0.25).

**Rationale:** This is O'Neill canon as written, not a relaxation. The
original O'Neill book contains an explicit exception clause stating:

> One of the last 5 years can be down if a new high is immediately reached.

Our prior implementation (`a1_require_all_positive=true` on a 3-year window)
was **stricter than O'Neill literal canon**. This override applies the
exception clause as documented in the book.

**Source:** O'Neill book, transcribed in
[ssshah86/CAN-SLIM-screener](https://github.com/ssshah86/CAN-SLIM-screener).
Cross-referenced with
[AAII March 2026 article](https://insights.aaii.com/p/can-slim-seven-attributes-that-set),
which notes the multi-year positive streak is "the most stringent independent
filter" — i.e. literal strict-positive enforcement is stricter than the canon
it claims to implement.

**Backtest motivation:** Phase 3 backtest on PR13 HEAD `8af3c9e` produced 0
trades across a 4,916-symbol PIT-clean universe over 2017-2022 IS. Diagnostic
run `diag4` (May 2026) confirmed `a1.no_cagr` as the top fail category,
primarily driven by FY2020 COVID negative-EPS rows for non-tech sectors.

### Interaction with literal canon flags

When `a1_max_negative_years_in_5y > 0`, `canon.a.require_all_positive` is
intentionally **ignored** by `canslim.strategy.gates.evaluate_a`. The
exception clause IS the replacement policy; running both gates serially
would either contradict O'Neill (strict-positive wins) or double-count
(both passed → same outcome as exception alone). The routing logic in
`gates.evaluate_a` makes the choice explicit and the docstring on
`canslim.data.fundamentals.evaluate_a1_o_neill` records the contract.

**Added in:** PR15.

## Removed / Reverted

(none yet)

## Conventions for future additions

- One section per override entry. Heading is the override key(s).
- Required subsections: **Replaces**, **Effect**, **Rationale**, **Source**,
  **Backtest motivation** (if added in response to a backtest finding),
  and **Added in** (PR number).
- Cite primary source. GitHub implementations may be cited as transcription
  sources but must reference the underlying book / paper / methodology.
- If two overrides interact, document the interaction in a shared "Interaction"
  block at the end of the most recent section.
