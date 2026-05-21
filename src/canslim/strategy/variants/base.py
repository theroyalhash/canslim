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

    PR52 — the Protocol carries two additional class-level knobs that
    govern UPSTREAM pre-filters in ``engine_scan.scan_candidates``:

    * :py:attr:`l_rs_threshold` is the minimum canon-scale RS
      percentile (0..99) a symbol must hit BEFORE
      ``evaluate_entry`` is called. Canon default = 85; relaxed
      variants (e.g. breakout52w) lower it. Note that the relaxed
      number must still be above 0; setting it to 0 disables the
      pre-filter entirely (variants doing their own RS evaluation
      — e.g. via features cache ``rs_rank_252`` — may legitimately
      want that).
    * :py:attr:`requires_canonical_pattern` toggles the canonical
      cup/handle/VCP/flat-base pre-filter (``detect_any``). Canon
      default = True. Variants whose own entry signal IS the
      pattern (52-week breakout, pure momentum) set this False;
      ``ctx.pattern`` is then passed as ``None`` and the variant
      is responsible for self-validating the entry signal.

    Both knobs default to the canon CANSLIM screen so that any
    historical variant that was written before PR52 retains its
    pre-PR52 behaviour unless it explicitly overrides them.
    """

    name: str
    l_rs_threshold: int
    requires_canonical_pattern: bool

    def evaluate_entry(
        self,
        ctx: EntryContext,
        canon: CanonView,
    ) -> tuple[bool, list[GateResult]]:
        """Evaluate the cascade for one (symbol, bar). Pure / deterministic."""
        ...


__all__ = ["StrategyVariant"]
