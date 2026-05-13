"""Small typed coercion helpers used across modules.

Polars `Series.item()` and `DataFrame.row(..., named=True)` return broad
Union types (Decimal | str | bytes | date | ...) that mypy --strict
rejects when passed straight to `float()`. The wrappers below funnel
through `cast(float, ...)` to keep call sites readable without sprinkling
explicit casts everywhere.
"""

from __future__ import annotations

from typing import cast


def to_float(value: object, *, default: float = 0.0) -> float:
    """Coerce a polars-derived value to float. None or non-numeric -> default."""
    if value is None:
        return default
    try:
        return float(cast(float, value))
    except (TypeError, ValueError):
        return default


def to_int(value: object, *, default: int = 0) -> int:
    """Coerce a polars-derived value to int. None or non-numeric -> default."""
    if value is None:
        return default
    try:
        return int(cast(int, value))
    except (TypeError, ValueError):
        return default


__all__ = ["to_float", "to_int"]
