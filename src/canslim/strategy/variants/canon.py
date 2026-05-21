"""CAN SLIM canon variant (Issue #44 Gap 1).

A literal adapter over ``canslim.strategy.gates.evaluate_all`` \u2014 NO
logic is moved here. The point of this PR is invariance for the
default path: every byte of output for a default-canon backtest run
must match HEAD before the variant infrastructure was introduced.
"""

from __future__ import annotations

from canslim.strategy.canon_view import CanonView
from canslim.strategy.gates import EntryContext, GateResult, evaluate_all


class CanonStrategy:
    """Literal CAN SLIM CAN SLI cascade (today's behaviour).

    The class body is a one-liner delegate so future readers cannot
    accidentally introduce a behavioural drift here; any change to
    the canon cascade still lives in ``canslim.strategy.gates``.
    """

    name = "canon"
    # PR52 — canon uses the literal CANSLIM L-gate threshold (canon.yaml
    # ``l1_rs_entry_threshold = 85``) and the canonical pattern
    # pre-filter. Mirror the canon defaults here so engine_scan reads a
    # single source per variant; the actual canon.yaml value is still
    # the runtime contract for the canon L-gate itself.
    l_rs_threshold = 85
    requires_canonical_pattern = True

    def evaluate_entry(
        self,
        ctx: EntryContext,
        canon: CanonView,
    ) -> tuple[bool, list[GateResult]]:
        return evaluate_all(ctx, canon)


__all__ = ["CanonStrategy"]
