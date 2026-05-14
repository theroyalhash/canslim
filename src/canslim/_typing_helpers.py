"""Small typed coercion helpers used across modules.

Polars `Series.item()` and `DataFrame.row(..., named=True)` return broad
Union types (Decimal | str | bytes | date | ...) that mypy --strict
rejects when passed straight to `float()`. The wrappers below funnel
through `cast(float, ...)` to keep call sites readable without sprinkling
explicit casts everywhere.
"""

from __future__ import annotations

from datetime import date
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


def to_date(value: object) -> date:
    """Cast a polars-derived value to a `datetime.date`.

    Polars `Series.max()` / `Series.min()` on a Date column return a broad
    Union (`int | float | Decimal | date | time | timedelta | str | bytes |
    list[Any] | None`) that mypy --strict rejects when handed straight to a
    function expecting `date`. This helper asserts the runtime invariant.

    Raises TypeError if the value is None or not a `date` — callers must
    only pass values they have already verified are non-empty (e.g. by
    checking `df.height > 0`).
    """
    if not isinstance(value, date):
        raise TypeError(f"expected datetime.date, got {type(value).__name__}: {value!r}")
    return value


__all__ = ["to_date", "to_float", "to_int"]
