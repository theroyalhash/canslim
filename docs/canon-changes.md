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

(none — PR17 reverted PR15's O'Neill A1 additive override. The override
mechanism remains in place; future experiments should override existing
canonical keys from `canon.yaml` rather than introducing additive fields.)

## Removed / Reverted

### PR17 — Revert of PR15 O'Neill A1 exception clause (2026-05-14)

Removed the two additive overrides shipped in PR15:

- `a1_max_negative_years_in_5y`
- `a1_require_recent_high_year`

Along with the supporting system code in `canslim/data/fundamentals.py`
(`evaluate_a1_o_neill`, `A1Result`), the routing branch in
`canslim/strategy/gates.evaluate_a`, and the two new fields in
`CanonView._AGate`.

**Reasoning:** project law states that the system code in `src/` must
implement literal CAN SLIM (PR13 baseline). Parameter experiments live
ONLY in `config/canon_overrides*.yaml` via the generic merge mechanism.
PR15 violated that law by introducing the exception clause as code in
`src/`, presented as part of the override "mechanism". PR17 separates
the two: the generic merge stays; the specific O'Neill code is gone.

After this revert, system behaviour equals PR13 baseline byte-identical.
Future experiments (including the O'Neill exception clause itself, if
desired) must ship through `config/canon_overrides*.yaml` using keys
that already exist in `canon.yaml`.

## Conventions for future additions

- One section per override entry. Heading is the override key(s).
- Required subsections: **Replaces**, **Effect**, **Rationale**, **Source**,
  **Backtest motivation** (if added in response to a backtest finding),
  and **Added in** (PR number).
- Cite primary source. GitHub implementations may be cited as transcription
  sources but must reference the underlying book / paper / methodology.
- If two overrides interact, document the interaction in a shared "Interaction"
  block at the end of the most recent section.
