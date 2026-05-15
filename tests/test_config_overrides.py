"""Tests for the canon override mechanism.

The mechanism was introduced in PR15. PR17 reverted the specific O'Neill
additive keys but kept the generic merge infrastructure for future
operational experiments.
"""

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
    """`load_canon_pure` reads canon.yaml only; the merge path is bypassed."""
    canon_path = tmp_path / "canon.yaml"
    _write_canon_min(canon_path)
    merged = load_canon_pure(canon_path)
    assert merged["version"] == "0.1.0"
    # `a_gate` is the only non-header section in the minimal fixture.
    assert "a_gate" in merged


def test_load_canon_overrides_existing_canon_key(tmp_path: Path) -> None:
    """Generic merge: an override on a top-level canon key wins.

    Mirrors how PR18+ experiments are expected to ship — by overriding
    keys that already exist in canon.yaml (no new additive fields).
    """
    canon_path = tmp_path / "canon.yaml"
    override_path = tmp_path / "canon_overrides.yaml"
    canon_path.write_text(
        'version: "0.1.0"\n'
        'canon_book_reference: "test fixture"\n'
        'experiment_label: "literal"\n',
        encoding="utf-8",
    )
    # `experiment_label` already exists in canon -> override is the canonical
    # path; no additive whitelist entry needed.
    override_path.write_text('experiment_label: "alt-policy"\n', encoding="utf-8")
    merged = load_canon(canon_path, overrides_path=override_path)
    assert merged["experiment_label"] == "alt-policy"
    # Other canon keys untouched.
    assert merged["version"] == "0.1.0"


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


def test_default_overrides_file_has_no_active_keys() -> None:
    """The shipped `config/canon_overrides.yaml` must be comment-only after
    PR17. If a future experiment lands a key here, this test will fail and
    that PR must add a paired entry to docs/canon-changes.md."""
    pure = load_canon_pure()
    merged = load_canon()
    # Top-level key sets should match. Section contents may differ if a
    # future PR adds a nested override; this test guards only the additive
    # surface (new top-level keys).
    new_keys = set(merged.keys()) - set(pure.keys())
    assert new_keys == set(), (
        f"canon_overrides.yaml introduced unexpected top-level keys: {new_keys}. "
        "If intentional, document each in docs/canon-changes.md and (for "
        "additive keys) add to canslim.config._ADDITIVE_OVERRIDE_KEYS."
    )


def test_load_canon_pure_ignores_default_override() -> None:
    """`load_canon_pure()` must never apply overrides even when the default
    override file exists on disk. This protects diff tooling and audit paths."""
    pure = load_canon_pure()
    # The post-PR17 override file is comment-only; the assertion below would
    # also catch a future regression where load_canon_pure starts merging.
    merged = load_canon()
    # `pure` is a subset of `merged` for any keys present in both.
    for key in pure:
        assert pure[key] == merged[key], f"load_canon_pure({key!r}) drifted from canon.yaml literal"


def test_additive_override_keys_documented() -> None:
    """Forcing function: every entry in _ADDITIVE_OVERRIDE_KEYS must also
    appear in docs/canon-changes.md.

    After PR17, the whitelist is empty by convention; this test still acts
    as a tripwire for the next PR that adds an additive key without docs.
    """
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
    # Canon header intact, no spurious keys.
    assert merged["version"] == "0.1.0"
    assert set(merged.keys()) == {"version", "canon_book_reference", "a_gate"}


# ---------------------------------------------------------------------------
# Deep-merge tests (PR24)
# ---------------------------------------------------------------------------


def test_deep_merge_preserves_sibling_keys(tmp_path: Path) -> None:
    """The exact PR24 regression: nested override must NOT wipe sibling keys.

    Before deep-merge, `canon.update({"a_gate": {"a1_require_all_positive": False}})`
    replaced the entire `a_gate` section with a single-key dict and the
    downstream `CanonView.from_dict()` blew up on the missing siblings.
    """
    canon_path = tmp_path / "canon.yaml"
    override_path = tmp_path / "canon_overrides.yaml"
    canon_path.write_text(
        'version: "0.1.0"\n'
        'canon_book_reference: "test fixture"\n'
        "a_gate:\n"
        "  a1_min_eps_cagr_3y: 0.25\n"
        "  a1_require_all_positive: true\n"
        "  a2_min_ttm_eps_yoy: 0.15\n",
        encoding="utf-8",
    )
    override_path.write_text(
        "a_gate:\n  a1_require_all_positive: false\n",
        encoding="utf-8",
    )
    merged = load_canon(canon_path, overrides_path=override_path)
    a = merged["a_gate"]
    assert a["a1_require_all_positive"] is False
    # Siblings preserved (the bug was that they were wiped).
    assert a["a1_min_eps_cagr_3y"] == 0.25
    assert a["a2_min_ttm_eps_yoy"] == 0.15


def test_deep_merge_three_levels() -> None:
    """Depth > 2 still merges correctly. canon.yaml is two-level today but
    the helper must not be implicitly bounded."""
    from canslim.config import _deep_merge

    base = {"x": {"y": {"z": 1, "keep_me": "yes"}}}
    overlay = {"x": {"y": {"z": 2, "w": 3}}}
    merged = _deep_merge(base, overlay)
    assert merged == {"x": {"y": {"z": 2, "w": 3, "keep_me": "yes"}}}


def test_deep_merge_list_replaces_not_concats() -> None:
    """Lists are NOT concatenated. An override list is the full replacement."""
    from canslim.config import _deep_merge

    base = {"a": {"x": [1, 2, 3]}}
    overlay = {"a": {"x": [9]}}
    merged = _deep_merge(base, overlay)
    assert merged == {"a": {"x": [9]}}


def test_deep_merge_none_override_sets_null() -> None:
    """Explicit `None` in the override propagates through (deliberate null)."""
    from canslim.config import _deep_merge

    base = {"a": {"x": 5}}
    overlay: dict[str, dict[str, object]] = {"a": {"x": None}}
    merged = _deep_merge(base, overlay)
    assert merged == {"a": {"x": None}}


def test_recursive_type_mismatch_raises(tmp_path: Path) -> None:
    """A nested scalar-vs-string swap must be caught with the dotted path
    in the error message."""
    canon_path = tmp_path / "canon.yaml"
    override_path = tmp_path / "canon_overrides.yaml"
    canon_path.write_text(
        'version: "0.1.0"\n'
        'canon_book_reference: "test fixture"\n'
        "a_gate:\n"
        "  a1_min_eps_cagr_3y: 0.25\n",
        encoding="utf-8",
    )
    override_path.write_text(
        'a_gate:\n  a1_min_eps_cagr_3y: "0.25"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"a_gate\.a1_min_eps_cagr_3y") as exc:
        load_canon(canon_path, overrides_path=override_path)
    assert "type mismatch" in str(exc.value).lower()


def test_recursive_bool_vs_int_caught(tmp_path: Path) -> None:
    """`bool` is a subclass of `int` in Python; the validator must reject
    `1` in place of `True` even though `isinstance(True, int)` is True."""
    canon_path = tmp_path / "canon.yaml"
    override_path = tmp_path / "canon_overrides.yaml"
    canon_path.write_text(
        'version: "0.1.0"\n'
        'canon_book_reference: "test fixture"\n'
        "a_gate:\n"
        "  a1_require_all_positive: true\n",
        encoding="utf-8",
    )
    override_path.write_text(
        "a_gate:\n  a1_require_all_positive: 1\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"a_gate\.a1_require_all_positive"):
        load_canon(canon_path, overrides_path=override_path)


def test_repro_h1_override_loads_cleanly(tmp_path: Path) -> None:
    """End-to-end repro from issue #24: a real H1-shaped override against
    the real canon.yaml + CanonView. Must NOT raise; sibling values
    preserved; the overridden flag flipped."""
    from canslim.strategy.canon_view import CanonView

    repo_root = Path(__file__).resolve().parents[1]
    canon_path = repo_root / "config" / "canon.yaml"
    override_path = tmp_path / "canon_overrides_h1_repro.yaml"
    override_path.write_text(
        "a_gate:\n  a1_require_all_positive: false\n",
        encoding="utf-8",
    )
    merged = load_canon(canon_path, overrides_path=override_path)
    cv = CanonView.from_dict(merged)
    assert cv.a.require_all_positive is False
    # Sibling preserved: this is the exact KeyError that PR24 fixes.
    assert cv.a.min_eps_cagr_3y == 0.25
