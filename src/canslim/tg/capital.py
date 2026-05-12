"""/deposit governance (Phase 4).

capital.yaml is TG-only. Three numbers:
  - locked_capital  (trading)
  - actual_equity   (auto-tracked EOD)
  - excess_equity   (buffer, untraded)
"""

from __future__ import annotations


def deposit_set(amount_usd: float) -> None:
    """Set locked_capital via TG. Audit-logged to postgres."""
    _ = amount_usd
    raise NotImplementedError("Phase 4")
