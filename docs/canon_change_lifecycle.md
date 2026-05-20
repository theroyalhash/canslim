# Canon-Change Lifecycle SOP

Procedural source of truth for designing, reviewing, merging, validating,
and (when required) reverting any change to `config/canon.yaml`.

This document is self-contained. Any future operator — owner, agent,
or a separate Canslim engineer instance — should be able to drive a
canon-change PR end-to-end by following only this file, without
verbal handoff.

SOP version: v2 (2026-05-20) — adds §4a probe-first law and §8a
fast-path revert. See `docs/canon_changelog.md` for canon history;
this file governs the process, not the content.

---

## 1. Purpose

`config/canon.yaml` is the literal O'Neil-canon representation of the
strategy. It is treated specially because it is the only place where a
small textual edit can silently change the meaning of every backtest,
every audit log, and every downstream comparison across all phases.

**ЗАКОН 2** (project laws): `config/canon.yaml` is **immutable in
feature PRs**. Every value mutation, key addition, or key removal
ships in a dedicated `canon-change/...` PR with explicit owner
approval.

Until now that rule has been enforced procedurally — by reviewer
attention, not by tooling. This SOP closes the governance gap by
making the lifecycle explicit, append-only, and self-auditable, so:

- Reviewers have one place to look up what a canon-change PR must contain.
- The registry of "what canon is currently in effect, and was it
  validated?" lives in-repo, not in chat or in someone's head.
- A revert has the same shape as any other canon-change — no
  `git revert` hacks, no out-of-band reversals.

## 2. What counts as a canon-change

A canon-change is **any** of:

- A value mutation of an existing scalar in `config/canon.yaml`.
- Addition of a new key in `config/canon.yaml` (any nesting level).
- Removal of an existing key from `config/canon.yaml`.
- A structural reshape (renaming, regrouping) of `config/canon.yaml`
  keys, even if all numerical values are preserved.

The following are **NOT** canon-changes and ship in normal PRs:

- Comments-only edits to `config/canon.yaml`. (See §9 — there is no
  automated check that enforces "comments-only"; reviewers must
  verify the YAML parse round-trips bit-identical.)
- Refactors of `src/canslim/strategy/canon_view.py` (or other
  consumers) that preserve every `CanonView` field's value
  bit-identical for the existing `config/canon.yaml`.
- Edits to `config/canon_overrides.yaml` — the override mechanism is
  the operational deviation channel (see `docs/canon-changes.md`) and
  is intentionally separate from canon-change PRs. Override edits
  ship as feature or experiment PRs and do **not** require the
  canon-change branch convention.

> Aside: an earlier draft of this SOP referred to
> `config/experiments/*.yaml`. That directory does not exist in this
> repo — overrides live in `config/canon_overrides.yaml` only. If/when
> experiment-specific override files arrive, this list will be
> updated by a follow-up `chore(docs)` PR.

## 3. Branch + PR conventions

- **Branch name**: `canon-change/<short-topic>`
  (e.g. `canon-change/pr32-armed-setup-params`,
  `canon-change/pr32c-armed-window-relax`,
  `canon-change/revert-pr32c-armed-window-relax`).
- **PR title prefix**: `canon-change(<gate-or-section>): <one-line summary>`
  (e.g. `canon-change(n_gate): PR32c — relax armed-setup watchdog window`).
- **PR contents — exhaustive whitelist**:
  - `config/canon.yaml` (the actual edit).
  - Test files pinning the new on-disk values (typically
    `tests/test_pr<N>*_canon_*.py`).
  - One appended entry in `docs/canon_changelog.md`.
  - One `[Unreleased]` block in `CHANGELOG.md`.
  - Optional: one `docs/<topic>.md` rationale document (e.g.
    PR32a referenced `docs/pr32_armed_setup_design.md`, although that
    doc itself was authored under PR32b).
- **Explicitly forbidden in a canon-change PR**:
  - Any change under `src/` (no engine, no strategy, no helpers).
  - Any change to non-canon test files unrelated to the new values.
  - Any new feature, refactor, or unrelated docs.
- **Parameter-count line in `docs/canon_changelog.md`**: every entry
  MUST state old → new totals, even if the count is unchanged
  (e.g. `Param count: 86 → 86` for a value-only edit). Convention
  established by PR32a.

## 4. Required diff contents — author checklist

Copy this checklist into the PR description and tick each box before
requesting review.

- [ ] `config/canon.yaml` value(s) updated, with an inline
      `# PR<N>: old -> new` provenance comment on (or directly above)
      each touched line. The comment survives forever — it is the
      single-line audit trail at the point of change.
- [ ] Header `Parameter count: N` line in `config/canon.yaml` updated
      if and only if keys were added or removed (value-only edits do
      not change the count).
- [ ] `tests/test_*_canon_*.py` (or new equivalent) assertions
      updated to pin the new on-disk values, including loud-failure
      tests for any added required keys. Existing canon-view tests
      must stay green.
- [ ] `docs/canon_changelog.md` entry appended with at minimum:
  - Date (`YYYY-MM-DD`) and PR number.
  - Each touched key, old → new value.
  - Rationale, referencing the empirical artifact that motivated it
    (probe CSV path, baseline `report.md` path, or owner decision
    log). No empirical artifact → no canon-change.
  - **Baseline backtest reference**: full path to the most recent
    validated run plus the git sha at that run (e.g.
    `Baseline: runs/phase4_pr32_a4/report.md, git sha 13092138`).
  - Expected first-order effect on the next run, stated as a
    falsifiable prediction (e.g. "n_trades_OOS expected to rise
    from 0 to ≥ 50").
  - Param count: `M → N` arithmetic line.
  - Owner approval line: `Owner approval: <name>, session
    YYYY-MM-DD.`
- [ ] `CHANGELOG.md` `[Unreleased] — PR<N>` block with:
  `### Changed`, `### Tests`, `### Docs`, `### Out of scope`
  subsections. Keep prose tight — one paragraph per subsection.
- [ ] **PR description** includes a baseline metrics table from the
      most recent acceptance run. At minimum:
      `n_trades_total`, `n_trades_OOS`, `Calmar_OOS`, and any
      `scan_funnel_summary` aggregates relevant to the change
      (e.g. `armed_new / fired_armed / expired_armed` for an N-gate
      change). The table is the empirical anchor of the "rationale".
- [ ] **PR description cites the probe artifact** establishing the
      binding constraint (see §4a). For exception cases, the
      `exception: owner override` tag is present in the
      `docs/canon_changelog.md` entry with a one-line rationale.

## 4a. Probe-first law (binding-constraint citation)

A canon-change PR that mutates an existing scalar value MUST cite a
probe-findings artifact establishing the **binding constraint** that
the change targets. "Binding constraint" means: the empirical driver
of the metric the change is trying to move — not a hypothesis about
which knob might help.

### What counts as a valid probe citation

- A run artifact under `runs/<probe>/` produced by a diagnostic CLI
  flag (e.g. `--probe-c-a-reasons`), summarised in a
  `docs/probe_*.md` writeup, that shows the specific dimension being
  relaxed is responsible for a measurable share of the failing
  metric. Examples:
  - "C/A funnel probe at `docs/probe_p_ca_fail_reasons.md` shows
    `c1.eps_yoy=*<0.15` accounts for 37% of all C-gate rejects on the
    A4 IS run; this PR relaxes `c1.eps_yoy` from 0.15 to 0.12."
  - "Armed-setup-expiry probe at `docs/probe_n_expiry.md` shows
    median time-to-fire = 14 bars across `fired_armed` events; this
    PR widens `setup_window_days` from 10 to 14."

### What does NOT satisfy probe-first

- "Intuition" or "feel".
- "O'Neil canon says X" — the original canon is the value we are
  trying to move away from; quoting it as justification is circular.
- "Kitchen-sink rationale" — i.e. relaxing several gates at once
  because one of them might help. The whole point of the probe is to
  pick the binding gate.
- A baseline run alone. A baseline tells you what current canon
  yields; only a probe tells you which canon dimension is binding.
  The two are complementary; both are usually needed in the PR
  description, but only the probe satisfies §4a.

### Exceptions (no probe required)

- **First-of-phase canon-change introducing new keys**
  (PR32a-style extension) where no prior baseline exists to probe.
- **Pure structural reshape** (rename / regroup) with no value
  change.
- **Reverts** — see §8 / §8a. They cite the failed acceptance run
  instead.
- **Owner-decision overrides** logged in `docs/canon_changelog.md`
  with an explicit `exception: owner override` tag and a one-line
  rationale. Use sparingly; each exception is process debt and
  should be backfilled with a probe in a follow-up PR when feasible.

### Why this law

The PR32c → PR32d cycle (canon-relax → validation FAIL → revert) was
empirically more expensive than the original PR32b feature build.
Had PR32c been gated on a probe-findings citation, we would have run
the C/A probe first, seen that the watchdog window was not the
binding constraint, and skipped PR32c entirely. Cost of one
failed-guess canon-change cycle: 1 forward PR + 1 acceptance run +
1 revert PR + 1 follow-up run = ~4 cycles. Cost of probe-first:
1 probe PR + 1 probe run = ~2 cycles.

## 5. Review gate

- **CI**: `make ci-local` must be green locally; `ci` GitHub check
  must be green on the PR. CI runs unit tests only — it does NOT run
  a backtest. A passing CI is necessary, not sufficient.
- **Reviewer**: owner. Approval is explicit (squash-merge button
  click in the GitHub UI). No self-merge for canon-change PRs.
- **Merge state**: `mergeStateStatus == CLEAN` and
  `mergeable == MERGEABLE` before merge — verify via
  `gh pr view <N> --json mergeable,mergeStateStatus`.
- **Force-push**: not allowed on `canon-change/*` branches once a
  review has begun. If a substantive change is needed mid-review,
  push a follow-up commit; squash will collapse them on merge.

## 6. Post-merge validation lifecycle

This is the missing piece today. Until this SOP lands, a canon-change
was effectively "merged = done". The actual lifecycle has five steps,
and a PR is not fully ratified until step 4.

### Step 1 — Pull and run on VPS

Owner pulls `main` on VPS (`git pull --ff-only`) and runs the relevant
phase runbook. For PR32b that runbook lived in
`scripts/phase4_pr32_a4_runbook.sh`; the per-PR runbook (or a
reference to it) belongs in the canon-change PR description.

### Step 2 — Capture provenance

The run produces `runs/phase<N>_<topic>/report.md` carrying the full
8-field provenance header established in PR21: canon sha256, override
sha256, git commit, universe sha256, CLI args, `scan_funnel_summary`
aggregates, `n_trades`, equity. Without this header the run is not a
valid baseline candidate.

### Step 3 — Open a validation PR

Owner (or agent on owner's behalf) opens a
`chore/<topic>-validation` PR — **NOT** another canon-change PR —
adding exactly **one line** to the relevant entry in
`docs/canon_changelog.md`:

```
**Validated YYYY-MM-DD**: n_trades_OOS=<N>, n_trades_total=<N>,
Calmar_OOS=<X.XX>; report at runs/phase<N>_<topic>/report.md; git sha
<short-sha>.
```

This single line converts the changelog entry from prediction
("expected first-order effect") to record ("here is what actually
happened"). The original entry is **not** edited — append only.

### Step 4 — Ratify or escalate

- If the validation line shows metrics that pass the DoD of the
  originating PR (e.g. `n_trades_OOS ≥ 50` for PR32b): merge the
  validation PR. The canon-change is now **ratified** and becomes the
  current baseline (see §7).
- If metrics regress against baseline or miss DoD: do **not** edit
  the changelog further. Proceed to step 5.

### Step 5 — Revert (if needed)

Open `canon-change/revert-pr<N>-<topic>` per §8. This is a fresh
canon-change PR that restores the prior values — **not** a
`git revert`. Both the forward entry and the revert entry stay in
`docs/canon_changelog.md` permanently. The changelog is append-only;
history is the audit trail.

## 7. Baseline registry

There is no separate registry file. The tail of `docs/canon_changelog.md`
is the chronological canon history, and **it is** the registry.

Reading the registry:

- The most recent entry that carries a `**Validated**` line is the
  **current baseline** for its phase.
- An entry without a `**Validated**` line is **pending validation**.
  Downstream consumers (probes, comparison runs, the next
  canon-change PR's rationale) MUST NOT treat a pending entry as a
  baseline.
- If two entries exist for the same phase with `**Validated**` lines,
  the chronologically later one supersedes — but the earlier one is
  not deleted. (It may be referenced by an even later revert.)

Authoring rule for new canon-change PRs: the PR description MUST cite
the baseline run path and git sha explicitly. Example:

```
Baseline: runs/phase4_pr32_a4/report.md, git sha 13092138
(post-PR32b, A4 IS+OOS validated 2026-05-19).
```

If you cannot cite a baseline (e.g. truly first-of-phase canon-change),
state that explicitly: `Baseline: none — first canon-change of phase <N>.`

## 8. Revert protocol

When validation fails (§6 step 5):

- **Title**: `canon-change(<gate>): PR<N+k> revert PR<N> — <one-line reason>`.
  (Example: `canon-change(n_gate): PR32d revert PR32c — n_trades_OOS=12 below DoD≥50`.)
- **Branch**: `canon-change/revert-pr<N>-<topic>`.
- **Diff contents** — same whitelist as §3:
  - The inverse value mutation in `config/canon.yaml`, with an inline
    `# PR<N+k>: <revert-value> -> <restored-value> (revert PR<N>)` comment.
  - Tests updated to pin the restored values.
  - `docs/canon_changelog.md` entry citing:
    - The failed-run report path and git sha.
    - One-paragraph diagnostic: what regressed, why the hypothesis
      did not pan out.
    - `Param count: M → M` (a value-only revert preserves the count).
  - `CHANGELOG.md` `[Unreleased]` block.
- **Do NOT** use `git revert <sha>`. It produces a
  Conventional-Commits-illegal commit message
  (`Revert "canon-change(n_gate): ..."`) and bypasses the changelog
  entirely. Always re-author the inverse as a fresh canon-change PR.
- The forward entry and the revert entry both remain in the changelog
  forever. Append-only is a design property, not a recommendation.

See §8a for the fast-path applicable to most failed-acceptance
reverts.

## 8a. Fast-path revert (restoring a prior validated state)

When the revert restores values to the most recent `**Validated**`
entry in `docs/canon_changelog.md`, the revert PR follows a
shortened protocol — **same diff shape as §8**, but the review and
approval ceremony is reduced. The forward PR being reverted was an
open experiment that failed acceptance; the revert is a mechanical
rollback whose content is uniquely determined by the changelog entry
it reverses.

### Conditions for fast-path eligibility (ALL must hold)

- The diff in `config/canon.yaml` is **exactly the inverse** of the
  forward PR being reverted, per `git diff` — with the
  provenance-comment line as the only allowed delta (the revert
  comment carries its own `# PR<N+k>: ... (revert PR<N>)` tag, see
  §8).
- The forward PR being reverted has **no `**Validated**` line** in
  `docs/canon_changelog.md`. It was open, and validation failed.
- Tests pin the **restored** values, not new ones. No new test
  files.
- **No `src/` edits, no engine, no scan, no docs** beyond the
  `docs/canon_changelog.md` revert entry and the `CHANGELOG.md`
  `[Unreleased]` block.

### What the fast-path DROPS vs §3–§5

- **No standalone agent-written brief** in `docs/<topic>.md`. The
  `docs/canon_changelog.md` revert entry IS the brief.
- **No standalone deep-verify writeup.** The reviewer (owner)
  confirms the inverse-diff property by running
  `git diff main -- config/canon.yaml` on the revert branch, plus
  the assertion in the PR description that the diff is the exact
  inverse.
- **No baseline-table requirement** in the PR description. The
  failed-acceptance-run report path in the changelog entry is the
  evidence.
- **No §4a probe-first citation requirement.** A failed-experiment
  revert is justified by the empirical failure itself, not by a new
  probe.

### What the fast-path KEEPS

- The branch convention `canon-change/revert-pr<N>-<topic>`.
- The PR title convention from §8 (`canon-change(<gate>): PR<N+k>
  revert PR<N> — <one-line reason>`).
- The append-only `docs/canon_changelog.md` entry citing the
  failed-run report path, git sha, and one-paragraph diagnostic of
  what regressed.
- The `CHANGELOG.md` `[Unreleased]` block.
- Owner squash-merge approval. Self-merge still forbidden.
- Green CI (`make ci-local`).

### Out of fast-path — full §3–§5 ceremony required

- **Reverting a `**Validated**` entry.** This is a behavioural
  rollback, not a failed-experiment cleanup; it needs probe-first
  rationale per §4a.
- **Partial revert** (reverting some but not all keys touched by
  the forward PR). The asymmetry obscures the audit trail.
- **Revert combined with any other canon mutation.** Always one PR
  per axis of change.

## 9. Guardrails NOT in code (honest accounting)

Today's enforcement is procedural. Things that are **not** automated
and rely on reviewer attention:

- **No CI hook fails a feature PR that edits `config/canon.yaml`.**
  A motivated author could route a canon-change through a `feat/...`
  branch and CI would not complain. Caught only by reviewer.
- **No CI hook validates that a `canon-change/*` PR touches only the
  whitelisted file set (§3).** Caught only by reviewer.
- **No automatic backtest runs on canon-change PRs.** CI is unit
  tests only. Validation is owner-driven on VPS (§6).
- **No automatic baseline registry.** The changelog tail IS the
  registry — readable to humans, not parsed by any script.
- **No automatic provenance-mismatch detector** on baseline citations.
  If a PR description claims a baseline at sha `abc1234` and that sha
  is unreachable, nothing in CI flags it.

Future hardening candidates — explicitly **deferred** and **not** in
this PR:

- A `pre-commit` hook (or `make` target) that fails if
  `config/canon.yaml` is modified on a branch whose name does not
  match `^canon-change/`.
- A `pre-commit` hook that enforces §3's file whitelist on
  `canon-change/*` branches.
- A nightly CI job that runs a smoke backtest on the latest
  validated baseline and posts a diff comment.
- A structured registry file (e.g. `docs/canon_baselines.yaml`) that
  scripts can parse instead of grepping the changelog.

Each future-hardening item gets its own `chore(ci)` PR when prioritized.

## 10. Worked examples

- **PR32a (#32)** — canonical example of "introduce new canon keys".
  Added `n_gate.setup_window_days: 10` and
  `n_gate.setup_invalidation_pct: 0.08`; param count `84 → 86`;
  new on-disk values pinned in `tests/test_pr32a_canon_extension.py`;
  changelog entry cites the Phase 4 N-split probe as rationale. Used
  the `canon-change/pr32-armed-setup-params` branch and the
  `canon: add n_gate armed-setup params (PR32a, blocks PR32b)` title.

- **PR32c (#35)** — canonical example of "relax existing canon values
  after empirical baseline". Loosened the armed-setup watchdog window
  after the PR32b A4 acceptance run gave insufficient
  `n_trades_OOS`. Cites `runs/phase4_pr32_a4/report.md` as the
  baseline and post-PR32b git sha. Used the
  `canon-change/pr32c-armed-window-relax` branch.

- **PR32b (#33) — anti-example.** A 1777-LOC feature PR that
  introduced the Armed Setup Watchdog **without touching
  `config/canon.yaml` at all**. The required canon parameters had
  shipped one PR earlier (PR32a). This is the separation working
  correctly: features depend on canon, not the other way around;
  canon-change PRs ship in advance, then features consume the
  parameters.

- **PR32d (#37) — fast-path revert example (retroactively
  conformant).** Restored `n_gate.setup_window_days` and
  `n_gate.setup_invalidation_pct` to PR32a values after PR32c failed
  A4 acceptance. The inverse-diff property held; PR32c had no
  `**Validated**` line in `docs/canon_changelog.md` at the time of
  the revert. Under SOP v2, PR32d would have shipped without a
  standalone brief — the changelog revert entry alone is the
  rationale, and the inverse-diff property is mechanically
  verifiable from `git diff main -- config/canon.yaml`.

When opening the next canon-change PR, link to this SOP from the PR
description (e.g. `Process: see docs/canon_change_lifecycle.md`) and
follow §4 (or §8a, for fast-path reverts) verbatim.
