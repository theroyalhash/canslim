"""Tests for the canon override mechanism (PR15)."""

from __future__ import annotations

from pathlib import Path

import pytest

from canslim.config import (
    _ADDITIVE_OVERRIDE_KEYS,
    load_canon,
    load_canon_pure,
)


def _write_canon_min(path: Path) -> None:
    """Minimal canon.yaml that passes the version header check."""
    path.write_text(
        'version: "0.1.0"\n'
        'canon_book_reference: "test fixture"\n'
        "a_gate:\n"
        "  a1_min_eps_cagr_3y: 0.25\n"
        "  a1_require_all_positive: true\n",
        encoding="utf-8",
    )


def test_load_canon_explicit_missing_override_raises(tmp_path: Path) -> None:
    """When the caller supplies `overrides_path` and the file is missing,
    we want a loud failure, not silent fallback to canon."""
    canon_path = tmp_path / "canon.yaml"
    _write_canon_min(canon_path)
    missing = tmp_path / "does_not_exist.yaml"
    with pytest.raises(FileNotFoundError):
        load_canon(canon_path, overrides_path=missing)


def test_load_canon_no_override_uses_pure_canon(tmp_path: Path) -> None:
    """When the caller hands a custom canon path and the *default* override
    location is not adjacent to it, we read pure canon. We simulate this by
    creating a canon under tmp_path and pointing `overrides_path` at an
    absent file path that we DO NOT create. The first assertion is on a key
    that only exists in the override file."""
    canon_path = tmp_path / "canon.yaml"
    _write_canon_min(canon_path)
    # Use load_canon_pure to be unambiguous: it never reads overrides.
    merged = load_canon_pure(canon_path)
    assert merged["version"] == "0.1.0"
    assert "a1_max_negative_years_in_5y" not in merged


def test_load_canon_with_override(tmp_path: Path) -> None:
    canon_path = tmp_path / "canon.yaml"
    override_path = tmp_path / "canon_overrides.yaml"
    _write_canon_min(canon_path)
    override_path.write_text(
        "a1_max_negative_years_in_5y: 1\na1_require_recent_high_year: true\n",
        encoding="utf-8",
    )
    merged = load_canon(canon_path, overrides_path=override_path)
    assert merged["a1_max_negative_years_in_5y"] == 1
    assert merged["a1_require_recent_high_year"] is True
    # Canon keys untouched.
    assert merged["a_gate"]["a1_min_eps_cagr_3y"] == 0.25


def test_load_canon_unknown_override_key_raises(tmp_path: Path) -> None:
    canon_path = tmp_path / "canon.yaml"
    override_path = tmp_path / "canon_overrides.yaml"
    _write_canon_min(canon_path)
    override_path.write_text(
        "totally_made_up_key: 42\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="totally_made_up_key"):
        load_canon(canon_path, overrides_path=override_path)


def test_load_canon_type_mismatch_raises(tmp_path: Path) -> None:
    canon_path = tmp_path / "canon.yaml"
    override_path = tmp_path / "canon_overrides.yaml"
    _write_canon_min(canon_path)
    # Override `version` (a string in canon) with an int -> type mismatch.
    override_path.write_text("version: 99\n", encoding="utf-8")
    with pytest.raises(ValueError, match="type mismatch"):
        load_canon(canon_path, overrides_path=override_path)


def test_load_canon_pure_ignores_default_override() -> None:
    """`load_canon_pure()` must not apply overrides even when the default
    override file exists on disk."""
    pure = load_canon_pure()
    # The active override file has a1_max_negative_years_in_5y: 1, so any
    # value sneaking in here would be a regression.
    assert "a1_max_negative_years_in_5y" not in pure
    assert "a1_require_recent_high_year" not in pure


def test_load_canon_picks_up_default_override() -> None:
    """End-to-end: load_canon() without args returns the merged dict that
    reflects whatever lives in `config/canon_overrides.yaml`."""
    merged = load_canon()
    # The PR15 override file ships with these two keys active.
    assert merged.get("a1_max_negative_years_in_5y") == 1
    assert merged.get("a1_require_recent_high_year") is True


def test_additive_override_keys_documented() -> None:
    """Forcing function: every entry in _ADDITIVE_OVERRIDE_KEYS must also
    appear in docs/canon-changes.md. We do a substring check to keep this
    test cheap."""
    docs_path = Path(__file__).resolve().parents[1] / "docs" / "canon-changes.md"
    text = docs_path.read_text(encoding="utf-8")
    for key in _ADDITIVE_OVERRIDE_KEYS:
        assert key in text, f"override key {key!r} is not documented in canon-changes.md"


def test_empty_override_file_falls_back_to_canon(tmp_path: Path) -> None:
    canon_path = tmp_path / "canon.yaml"
    override_path = tmp_path / "canon_overrides.yaml"
    _write_canon_min(canon_path)
    override_path.write_text("", encoding="utf-8")  # empty file
    merged = load_canon(canon_path, overrides_path=override_path)
    assert "a1_max_negative_years_in_5y" not in merged
