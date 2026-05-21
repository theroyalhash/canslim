"""Per-bar funnel counters for ``scan_candidates`` (PR31).

Before this module, the entry-scan cascade in
``src/canslim/backtest/engine_scan.py`` produced a single ``list`` of
passing candidates with no record of how many symbols were rejected at
each step. Diagnosing a clean-zero baseline (``0 trades over 1575 bars``,
as in Phase 4.1) required a 5700-bundle probe script that re-implemented
the cascade outside the engine.

This module exposes:

  * ``ScanCounters`` — a small mutable dataclass with one counter per
    rejection point, plus a per-gate breakdown for the C/A/N/S/L/I leg.
    ``scan_candidates`` increments these as it walks the cascade.
  * ``ScanCounters.to_audit_line(bar_date)`` — one-line, grep-friendly
    rendering for ``state.audit_lines``.
  * ``ScanCounters.add(other)`` — in-place aggregation so the engine can
    fold the per-bar counters into one window-level total without
    keeping the per-bar instances alive past the loop iteration.
  * ``summary_line(label, n_bars, totals)`` — window-level audit line
    including a per-gate breakdown of ``fail_gates`` as percentages.

Design choices:

  * **No stdout**. PR30 owns stdout. This PR is pure audit-log work;
    every output goes through ``state.audit_lines`` so the persisted
    ``report.md`` carries the diagnostics.
  * **Always-on**. Bumping integer fields ``N≈5700`` times per bar is
    negligible vs. the existing per-symbol work. No CLI flag, no opt-in.
  * **Gate names** are the literal letters returned by
    ``GateResult.name`` in ``canslim.strategy.gates`` (``C``, ``A``,
    ``N``, ``S``, ``L``, ``I``). Anything outside that set is silently
    dropped to keep the counter robust to future additions.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import date
from typing import Final

# Canonical letter order for the gate-breakdown rendering. Must stay in
# sync with ``canslim.strategy.gates.evaluate_all``.
GATE_LETTERS: Final[tuple[str, ...]] = ("C", "A", "N", "S", "L", "I")

# PR46 (Issue #46) — letters emitted by the SEPA variant. Kept in a
# separate tuple so the canonical CANSLIM letter set above is the
# stable contract for the canon path, and SEPA-specific code can
# iterate this without polluting the canon audit line.
SEPA_LETTERS: Final[tuple[str, ...]] = ("T", "R", "Q")

# PR47 (Issue #47) — letters emitted by the Pure Momentum variant.
# ``M`` collides with the canon m-gate label conceptually but never
# in GateResult.name (canon evaluates m-gate at portfolio level, not
# via a per-symbol GateResult). The mapping below explicitly resolves
# each letter to its dataclass attribute, so the audit-line token
# names remain unambiguous (``gate_M_regime`` vs hypothetical canon
# ``gate_M``).
MOMENTUM_LETTERS: Final[tuple[str, ...]] = ("P", "M", "MOM")
_MOMENTUM_LETTER_TO_ATTR: Final[dict[str, str]] = {
    "P": "gate_P",
    "M": "gate_M_regime",
    "MOM": "gate_MOM",
}

# PR50 (Issue #50) — single new letter from the breakout52w variant.
# The B-gate replaces canon's N (new high) gate with a 52-week
# close-based breakout + relaxed screen; L (relaxed) is also emitted
# but uses the existing canon ``gate_L`` field for parity.
BREAKOUT_LETTERS: Final[tuple[str, ...]] = ("B",)


@dataclass(slots=True)
class ScanCounters:
    """Mutable per-bar funnel counters from ``scan_candidates``.

    Each rejection-point in the cascade bumps exactly one field. ``pass_all``
    increments only when a symbol survives every filter. ``gate_*`` track
    which letter was the first failing one inside the C/A/N/S/L/I leg —
    they are a strict sub-partition of ``fail_gates``.
    """

    not_alive: int = 0
    # Issue #44 Gap 2 — PIT runtime universe filter rejections.
    # Disjoint from `not_alive` and from the downstream cascade
    # fields; bumped by ``scan_candidates`` when ``EngineConfig
    # .universe_filter`` returns False for a symbol+bar.
    universe_filter_rejected: int = 0
    already_held: int = 0
    blacklisted: int = 0
    no_row: int = 0
    fail_universe: int = 0
    fail_rs: int = 0
    no_pattern: int = 0
    fail_gates: int = 0
    pass_all: int = 0

    # PR32b — Armed Setup Watchdog activity. Each field is bumped by the
    # state machine in `canslim.backtest.armed_setups`. The fields are
    # disjoint and additive to the cascade fields above (i.e. a symbol
    # that passes alive+universe+RS+pattern+C+A+N1 but fails N2 lands in
    # both `fail_gates` AND `armed_new` on the same bar).
    armed_new: int = 0  # setups newly armed this bar
    fired_armed: int = 0  # armed setups that broke pivot and fired
    expired_armed: int = 0  # armed setups dropped by window expiry
    invalidated_armed: int = 0  # armed setups dropped by close <= invalidation

    # Per-gate breakdown of `fail_gates`. Increments by exactly one each
    # time a gate evaluation short-circuits — the letter of the first
    # non-passing GateResult. The capital-letter suffixes are the
    # canonical CANSLIM gate labels (see ``canslim.strategy.gates``);
    # ruff's N815 mixed-case rule does not apply to domain identifiers.
    gate_C: int = 0  # noqa: N815
    gate_A: int = 0  # noqa: N815
    gate_N: int = 0  # noqa: N815
    gate_S: int = 0  # noqa: N815
    gate_L: int = 0  # noqa: N815
    gate_I: int = 0  # noqa: N815
    # PR46 (Issue #46) — SEPA variant adds T (Stage-2 trend template),
    # R (RS-earnings composite), Q (quality composite). All three are
    # zero on canon runs so the PR31 audit-line gold and PR45 invariance
    # contracts are preserved.
    gate_T: int = 0  # noqa: N815
    gate_R: int = 0  # noqa: N815
    gate_Q: int = 0  # noqa: N815
    # PR47 (Issue #47) — Pure Momentum variant adds P (prerequisites),
    # M_regime (SPY > MA200), MOM (mom_12_1 >= p90). Default zero on
    # canon and SEPA runs.
    gate_P: int = 0  # noqa: N815
    gate_M_regime: int = 0  # noqa: N815
    gate_MOM: int = 0  # noqa: N815
    # PR50 (Issue #50) — breakout52w variant adds a single B-gate
    # (52-week breakout + relaxed screen). Default zero on canon /
    # SEPA / momentum runs.
    gate_B: int = 0  # noqa: N815

    def record_gate_failure(self, letter: str) -> None:
        """Increment ``gate_<letter>`` if ``letter`` is a registered gate letter.

        Recognises canon letters (C/A/N/S/L/I, PR31), SEPA letters
        (T/R/Q, PR46), and Momentum letters (P/M/MOM, PR47). Unknown
        letters are tolerated (no-op) so a future variant adding new
        letters cannot blow up the audit path before its counter
        fields are declared.

        The Momentum ``M`` letter maps to ``gate_M_regime`` (not
        ``gate_M``) because the dataclass attribute name has to be
        unambiguous in summary tokens — see
        ``_MOMENTUM_LETTER_TO_ATTR``.
        """
        if letter in GATE_LETTERS or letter in SEPA_LETTERS or letter in BREAKOUT_LETTERS:
            attr = f"gate_{letter}"
            setattr(self, attr, getattr(self, attr) + 1)
            return
        momentum_attr = _MOMENTUM_LETTER_TO_ATTR.get(letter)
        if momentum_attr is not None:
            setattr(self, momentum_attr, getattr(self, momentum_attr) + 1)

    def add(self, other: ScanCounters) -> None:
        """In-place sum each integer field of ``other`` into ``self``."""
        for f in fields(self):
            setattr(self, f.name, getattr(self, f.name) + getattr(other, f.name))

    def total_seen(self) -> int:
        """Return the number of symbols that flowed through the cascade.

        Useful for the window-summary line to render totals as percentages
        without recomputing the sum from raw fields. The PR32b watchdog
        counters (`armed_new`, `fired_armed`, `expired_armed`,
        `invalidated_armed`) are deliberately EXCLUDED — they represent
        post-cascade events on a subset of `fail_gates`, not new visits
        through the cascade. Including them would double-count symbols.
        The PR44 ``universe_filter_rejected`` field IS included here
        because each filter reject is one cascade visit terminated
        early, mirroring ``not_alive`` semantics.
        """
        return (
            self.not_alive
            + self.universe_filter_rejected
            + self.already_held
            + self.blacklisted
            + self.no_row
            + self.fail_universe
            + self.fail_rs
            + self.no_pattern
            + self.fail_gates
            + self.pass_all
        )

    def to_audit_line(self, bar_date: date) -> str:
        """One-line, grep-friendly rendering for ``state.audit_lines``.

        The PR31 prefix and PR32b ``armed=(...)`` tail are preserved
        verbatim so existing log consumers keep working. PR44 (Gap 2)
        appends a ``uni_filter=N`` token ONLY when ``N > 0``, so
        runs that do not pass ``--universe-filter`` produce a line
        byte-identical to the post-PR32b format pinned by
        ``test_audit_line_format_contract``. The summary line
        (``scan_funnel_summary``) carries the running total under
        ``total_uni_filter=`` regardless.
        """
        base = (
            f"scan_funnel bar={bar_date.isoformat()} "
            f"not_alive={self.not_alive} held={self.already_held} "
            f"blacklisted={self.blacklisted} no_row={self.no_row} "
            f"fail_uni={self.fail_universe} fail_rs={self.fail_rs} "
            f"no_pattern={self.no_pattern} fail_gates={self.fail_gates} "
            f"(C={self.gate_C} A={self.gate_A} N={self.gate_N} "
            f"S={self.gate_S} L={self.gate_L} I={self.gate_I}) "
            f"pass={self.pass_all} "
            f"armed=(new={self.armed_new} fired={self.fired_armed} "
            f"expired={self.expired_armed} "
            f"invalidated={self.invalidated_armed})"
        )
        # PR45 and PR46 extension tokens are appended only when their
        # counters are non-zero, so the canon default path produces a
        # line byte-identical to the post-PR32b format pinned by
        # tests/test_scan_counters.py::test_audit_line_format_contract.
        if self.universe_filter_rejected > 0:
            base = f"{base} uni_filter={self.universe_filter_rejected}"
        if self.gate_T or self.gate_R or self.gate_Q:
            base = f"{base} sepa=(T={self.gate_T} R={self.gate_R} Q={self.gate_Q})"
        if self.gate_P or self.gate_M_regime or self.gate_MOM:
            base = (
                f"{base} momentum=(P={self.gate_P} "
                f"M_regime={self.gate_M_regime} MOM={self.gate_MOM})"
            )
        if self.gate_B:
            base = f"{base} breakout52w=(B={self.gate_B})"
        return base


def _pct(part: int, whole: int) -> float:
    """Safe percentage helper. Returns 0.0 when ``whole`` is non-positive."""
    if whole <= 0:
        return 0.0
    return 100.0 * part / whole


def summary_lines(*, label: str, n_bars: int, totals: ScanCounters) -> tuple[str, str]:
    """Two-line window summary: totals + per-gate failure percentages.

    The gate breakdown is expressed as a share of ``fail_gates`` (not of
    all rejections), which is the most directly actionable metric:
    "of the symbols that reached the C/A/N/S/L/I leg and failed, which
    letter killed them?". When ``fail_gates`` is zero the percentages
    are all 0.0% — truthful and harmless for grep.
    """
    parts = [
        f"scan_funnel_summary window={label} bars={n_bars}",
        f"total_not_alive={totals.not_alive}",
        f"total_uni_filter={totals.universe_filter_rejected}",
        f"total_held={totals.already_held}",
        f"total_blacklisted={totals.blacklisted}",
        f"total_no_row={totals.no_row}",
        f"fail_uni={totals.fail_universe}",
        f"fail_rs={totals.fail_rs}",
        f"no_pattern={totals.no_pattern}",
        f"fail_gates={totals.fail_gates}",
        f"pass={totals.pass_all}",
        # PR32b watchdog totals — appended so PR31 consumers are unaffected.
        f"armed_new={totals.armed_new}",
        f"fired_armed={totals.fired_armed}",
        f"expired_armed={totals.expired_armed}",
        f"invalidated_armed={totals.invalidated_armed}",
        # PR46 SEPA-letter totals. Substring-matched by tests, so
        # appending here is safe regardless of variant.
        f"total_gate_T={totals.gate_T}",
        f"total_gate_R={totals.gate_R}",
        f"total_gate_Q={totals.gate_Q}",
        # PR47 Momentum-letter totals. Same rationale as SEPA —
        # substring-matched downstream, always appended.
        f"total_gate_P={totals.gate_P}",
        f"total_gate_M_regime={totals.gate_M_regime}",
        f"total_gate_MOM={totals.gate_MOM}",
        # PR50 breakout52w letter total — always appended.
        f"total_gate_B={totals.gate_B}",
    ]
    head = " ".join(parts)
    gate_pct = " ".join(
        f"{letter}={_pct(getattr(totals, f'gate_{letter}'), totals.fail_gates):.1f}%"
        for letter in GATE_LETTERS
    )
    breakdown = f"gate_breakdown_pct: {gate_pct}"
    return head, breakdown


__all__ = [
    "BREAKOUT_LETTERS",
    "GATE_LETTERS",
    "MOMENTUM_LETTERS",
    "SEPA_LETTERS",
    "ScanCounters",
    "summary_lines",
]
