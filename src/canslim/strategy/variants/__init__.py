"""Strategy-variant registry (Issue #44 Gap 1).

A strategy variant is an alternative entry-gate cascade. The default
``canon`` variant wraps the literal CAN SLIM ``evaluate_all`` cascade
verbatim; future variants (SEPA, momentum, composite) will register
here without forking ``engine_scan``.

The registry is intentionally tiny — one dict, two helpers. Variants
are singletons: ``get_variant(name)`` returns a fresh instance each
call, but ``scan_candidates`` caches a module-level
:data:`_DEFAULT_VARIANT` for the default path so per-call
construction is zero-cost.
"""

from __future__ import annotations

from canslim.strategy.variants.base import StrategyVariant
from canslim.strategy.variants.breakout52w import Breakout52wStrategy
from canslim.strategy.variants.canon import CanonStrategy
from canslim.strategy.variants.momentum import MomentumStrategy
from canslim.strategy.variants.sepa import SepaStrategy

_REGISTRY: dict[str, type[StrategyVariant]] = {
    "breakout52w": Breakout52wStrategy,
    "canon": CanonStrategy,
    "momentum": MomentumStrategy,
    "sepa": SepaStrategy,
}


def list_variants() -> list[str]:
    """Return registered variant names in deterministic order."""
    return sorted(_REGISTRY.keys())


def get_variant(name: str) -> StrategyVariant:
    """Resolve a variant name to a fresh instance.

    Raises ``ValueError`` with the list of available names on miss so
    the CLI surface gives the operator actionable feedback rather
    than a stack trace.
    """
    if name not in _REGISTRY:
        raise ValueError(f"unknown strategy variant: {name!r}. Available: {list_variants()}")
    return _REGISTRY[name]()


__all__ = [
    "Breakout52wStrategy",
    "CanonStrategy",
    "MomentumStrategy",
    "SepaStrategy",
    "StrategyVariant",
    "get_variant",
    "list_variants",
]
