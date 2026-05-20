"""Abstract contract for strategy variants (Issue #44 Gap 1).

A variant owns exactly ONE method, :py:meth:`StrategyVariant.evaluate_entry`,
returning the same ``(bool, list[GateResult])`` tuple as the legacy
``canslim.strategy.gates.evaluate_all``. ``engine_scan.scan_candidates``
calls it inside the cascade-failure branch that PR31 instrumented
with the per-gate counter and PR32b extended with the arm buffer;
the variant's choice of letters / order is what makes a variant a
variant. ``GateResult.name`` and ``reason`` are still the audit
contract \u2014 the scan_counters / probe sinks key off them.

Variants MUST be deterministic and side-effect-free: no I/O, no
global state mutation. Per-bar determinism is the only way to keep
backtest results reproducible across CI runs and across
``--strategy-variant`` flips.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from canslim.strategy.canon_view import CanonView
from canslim.strategy.gates import EntryContext, GateResult


@runtime_checkable
class StrategyVariant(Protocol):
    """Pluggable entry-gate cascade.

    Subclasses implement :py:meth:`evaluate_entry` and declare a
    short string :py:attr:`name` matching their registry key.
    ``runtime_checkable`` is set so ``isinstance(x, StrategyVariant)``
    works in tests; we do not rely on it for dispatch.
    """

    name: str

    def evaluate_entry(
        self,
        ctx: EntryContext,
        canon: CanonView,
    ) -> tuple[bool, list[GateResult]]:
        """Evaluate the cascade for one (symbol, bar). Pure / deterministic."""
        ...


__all__ = ["StrategyVariant"]
