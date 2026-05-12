"""Configuration loader.

`canon.yaml` is IMMUTABLE across feature PRs. `local.yaml` carries env overrides.
Phase 1: load and validate canon shape. No runtime use yet.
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


def load_yaml(path: Path) -> dict[str, Any]:
    """Load a YAML file into a dict. Raises FileNotFoundError if missing."""
    if not path.is_file():
        raise FileNotFoundError(f"config not found: {path}")
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ValueError(f"expected mapping at top of {path}, got {type(data).__name__}")
    return data


def load_canon(path: Path | None = None) -> dict[str, Any]:
    """Load `config/canon.yaml`. Default path: `<repo>/config/canon.yaml`."""
    if path is None:
        path = Path(__file__).resolve().parents[2] / "config" / "canon.yaml"
    canon = load_yaml(path)
    # Validate header only in Phase 1; full structural model arrives in Phase 2.
    CanonVersion.model_validate({k: canon[k] for k in ("version", "canon_book_reference")})
    return canon
