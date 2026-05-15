"""Configuration loader.

`canon.yaml` is IMMUTABLE across feature PRs. It represents O'Neill literal
canon — the "north star".

Operational deviations live in a separate file: `config/canon_overrides.yaml`.
Each override key MUST be either:

  1. an existing canon.yaml key (overwrites the literal value), OR
  2. a key listed in `_ADDITIVE_OVERRIDE_KEYS` (new field, not in canon).

Adding a new additive override requires:
  - extending `_ADDITIVE_OVERRIDE_KEYS` here, AND
  - extending `CanonView` to consume the field, AND
  - documenting the override in `docs/canon-changes.md` with a primary source citation.

This forcing function keeps canon.yaml a pure literal of the book while
giving us a typed, audit-trailed mechanism for operational changes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class CanonVersion(BaseModel):
    """Minimal canon header validation. Full schema lands in Phase 2."""

    version: str = Field(..., pattern=r"^\d+\.\d+\.\d+$")
    canon_book_reference: str


# Additive override keys — fields that do NOT exist in canon.yaml but are
# legal in canon_overrides.yaml. Each key MUST be documented in
# docs/canon-changes.md before being added here. Order is irrelevant; the
# whitelist is a set.
#
# After PR17 revert: empty by convention. All operational experiments use
# existing canon.yaml keys (override path through canonical names like
# `min_eps_cagr_3y` and `require_all_positive`). This whitelist exists to
# permit FUTURE additive keys; adding one requires the paired entry in
# docs/canon-changes.md (forcing function lives in test_config_overrides).
_ADDITIVE_OVERRIDE_KEYS: frozenset[str] = frozenset()


def load_yaml(path: Path) -> dict[str, Any]:
    """Load a YAML file into a dict. Raises FileNotFoundError if missing."""
    if not path.is_file():
        raise FileNotFoundError(f"config not found: {path}")
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if data is None:
        # An empty YAML file parses to None. Treat as empty mapping.
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"expected mapping at top of {path}, got {type(data).__name__}")
    return data


def _default_canon_path() -> Path:
    return Path(__file__).resolve().parents[2] / "config" / "canon.yaml"


def _default_overrides_path() -> Path:
    return Path(__file__).resolve().parents[2] / "config" / "canon_overrides.yaml"


def _validate_header(canon: dict[str, Any]) -> None:
    """Validate the canon.yaml header. Full structural model arrives in Phase 2."""
    CanonVersion.model_validate({k: canon[k] for k in ("version", "canon_book_reference")})


def load_canon_pure(path: Path | None = None) -> dict[str, Any]:
    """Load `config/canon.yaml` WITHOUT any overrides applied.

    Use this for tooling, diff displays, or any code path that must see the
    literal canon unaltered (e.g. `python -m canslim canon --pure`).

    Regular runtime code should call `load_canon()` instead.
    """
    canon_path = path if path is not None else _default_canon_path()
    canon = load_yaml(canon_path)
    _validate_header(canon)
    return canon


def load_canon(
    path: Path | None = None,
    *,
    overrides_path: Path | None = None,
) -> dict[str, Any]:
    """Load canon.yaml with canon_overrides.yaml merged on top.

    Merge rules:
      - If `overrides_path` is None and the default override file is missing,
        return pure canon (current behaviour, fully backwards compatible).
      - Override values WIN over canon values for any key present in both.
      - Each override key MUST be either a top-level canon key or a member of
        `_ADDITIVE_OVERRIDE_KEYS`; unknown keys raise ValueError.
      - Override type MUST match the canon type if the key exists in canon;
        a type mismatch raises ValueError. Additive keys have no canon type
        to compare against, so any YAML type is accepted (consumer must
        validate via `CanonView`).

    Edge cases:
      - Empty override file -> behaves as pure canon.
      - Missing override file -> behaves as pure canon (unless `overrides_path`
        was explicitly supplied; in that case the missing path is an error).
    """
    canon_path = path if path is not None else _default_canon_path()
    canon = load_yaml(canon_path)
    _validate_header(canon)

    if overrides_path is None:
        candidate = _default_overrides_path()
        if not candidate.is_file():
            return canon
        overrides = load_yaml(candidate)
    else:
        # When the caller specified a path, do NOT silently accept a missing
        # file: that would mask test setup mistakes.
        overrides = load_yaml(overrides_path)

    if not overrides:
        return canon

    _validate_overrides(canon, overrides)
    return _deep_merge(canon, overrides)


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Recursive merge: overlay wins for non-dict values; dicts merge by key.

    Returns a NEW dict; does not mutate `base` or `overlay`. Lists
    REPLACE rather than concat — if an override supplies a list, it is the
    complete replacement set. `None` in the overlay is a deliberate null
    override and propagates through (already permitted by the type-check).

    Depth is unbounded. canon.yaml is two-level today but no caller should
    rely on that.
    """
    out = dict(base)
    for key, ov_value in overlay.items():
        base_value = out.get(key)
        if isinstance(ov_value, dict) and isinstance(base_value, dict):
            out[key] = _deep_merge(base_value, ov_value)
        else:
            out[key] = ov_value
    return out


def _scalar_type_mismatch(canon_value: Any, override_value: Any, path: str) -> str | None:
    """Compare two scalar values. Returns an error message or None.

    Rules mirror the previous shallow validator:
      - `None` on either side is a wildcard (allows deliberate null override).
      - `bool` is checked explicitly because Python's `bool` is a subclass
        of `int`; we must not accept `True` where canon says `1`.
      - `int`/`float` widen into each other (canon `1` -> override `1.0` OK).
      - Otherwise an exact `type()` match is required.
    """
    if canon_value is None or override_value is None:
        return None
    canon_is_bool = isinstance(canon_value, bool)
    override_is_bool = isinstance(override_value, bool)
    if canon_is_bool != override_is_bool:
        return (
            f"{path}: canon={type(canon_value).__name__}, "
            f"override={type(override_value).__name__}"
        )
    if canon_is_bool and override_is_bool:
        return None  # both bool, accept
    if isinstance(canon_value, int | float) and isinstance(override_value, int | float):
        return None  # int/float widen
    if type(canon_value) is not type(override_value):
        return (
            f"{path}: canon={type(canon_value).__name__}, "
            f"override={type(override_value).__name__}"
        )
    return None


def _validate_types_recursive(canon_value: Any, override_value: Any, path: str) -> list[str]:
    """Walk a canon/override pair and collect every type-mismatch error.

    Returns an empty list on full agreement. `path` is the dotted key
    path the caller is currently inspecting (`a_gate.a1_require_all_positive`)
    so the error message points at the exact offending leaf.

    None on either side is a wildcard. When BOTH sides are dicts we recurse
    only into keys present in the override; canon-only keys are not
    inspected (they keep their canon value untouched after the merge).
    """
    if canon_value is None or override_value is None:
        return []
    if isinstance(canon_value, dict) and isinstance(override_value, dict):
        errors: list[str] = []
        for key, ov in override_value.items():
            if key in canon_value:
                errors.extend(_validate_types_recursive(canon_value[key], ov, f"{path}.{key}"))
            # Override-only keys inside a nested dict are not constrained by
            # canon (they extend the section). The top-level unknown-key
            # whitelist already gates additive top-level keys.
        return errors
    mismatch = _scalar_type_mismatch(canon_value, override_value, path)
    return [mismatch] if mismatch is not None else []


def _validate_overrides(canon: dict[str, Any], overrides: dict[str, Any]) -> None:
    """Raise ValueError on unknown keys or type mismatches.

    Splits the failure modes so the error message tells the caller exactly
    what to fix:

      1. Top-level unknown-key check (every override key must exist in
         canon.yaml or be in `_ADDITIVE_OVERRIDE_KEYS`).
      2. Recursive type-mismatch check (every scalar leaf must agree with
         canon, traversing nested dicts).

    Additive top-level keys have no canon-stencil to compare against, so
    the recursive check is skipped for them.
    """
    canon_keys = set(canon.keys())
    allowed = canon_keys | _ADDITIVE_OVERRIDE_KEYS
    unknown = set(overrides.keys()) - allowed
    if unknown:
        raise ValueError(
            "unknown canon override keys (add to _ADDITIVE_OVERRIDE_KEYS in "
            f"canslim.config or fix the key): {sorted(unknown)}"
        )

    type_mismatches: list[str] = []
    for key, override_value in overrides.items():
        if key not in canon_keys:
            # Additive top-level key; no canon-stencil for recursive checks.
            continue
        type_mismatches.extend(_validate_types_recursive(canon[key], override_value, key))
    if type_mismatches:
        raise ValueError("canon override type mismatches: " + "; ".join(sorted(type_mismatches)))


__all__ = [
    "CanonVersion",
    "load_canon",
    "load_canon_pure",
    "load_yaml",
]
