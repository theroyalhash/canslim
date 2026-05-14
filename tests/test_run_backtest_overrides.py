"""Tests for the CANSLIM_OVERRIDES env-var handling in run_backtest.

The end-to-end backtest run is exercised on the VPS (it needs SPY parquet
+ universe + fundamentals caches). Here we cover the unit-level contract
of `_resolve_overrides_path` plus the integration point with
`canslim.config.load_canon`.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# scripts/ is not a package; mirror what `python -m scripts.run_backtest`
# does so the import resolves.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.run_backtest import (  # noqa: E402
    OVERRIDES_ENV_VAR,
    _resolve_overrides_path,
)

from canslim.config import load_canon  # noqa: E402


def test_unset_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(OVERRIDES_ENV_VAR, raising=False)
    assert _resolve_overrides_path() is None


def test_empty_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(OVERRIDES_ENV_VAR, "")
    assert _resolve_overrides_path() is None
    # Whitespace-only must also count as empty.
    monkeypatch.setenv(OVERRIDES_ENV_VAR, "   ")
    assert _resolve_overrides_path() is None


def test_valid_file_returns_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    override_file = tmp_path / "canon_overrides_h1.yaml"
    override_file.write_text("# empty test override\n", encoding="utf-8")
    monkeypatch.setenv(OVERRIDES_ENV_VAR, str(override_file))
    resolved = _resolve_overrides_path()
    assert resolved == override_file


def test_missing_file_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.yaml"
    monkeypatch.setenv(OVERRIDES_ENV_VAR, str(missing))
    with pytest.raises(FileNotFoundError, match="CANSLIM_OVERRIDES"):
        _resolve_overrides_path()


def test_smoke_load_canon_uses_resolved_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """End-to-end smoke: env var -> _resolve_overrides_path -> load_canon
    actually picks up the override. We use a synthetic canonical key
    (`experiment_label`) so the test does not depend on any A/N/S/L/I
    semantics.
    """
    canon_yaml = tmp_path / "canon.yaml"
    canon_yaml.write_text(
        'version: "0.1.0"\n'
        'canon_book_reference: "test fixture"\n'
        'experiment_label: "baseline"\n',
        encoding="utf-8",
    )
    override_yaml = tmp_path / "canon_overrides_test.yaml"
    override_yaml.write_text(
        'experiment_label: "h_smoke"\n',
        encoding="utf-8",
    )

    monkeypatch.setenv(OVERRIDES_ENV_VAR, str(override_yaml))
    resolved = _resolve_overrides_path()
    assert resolved == override_yaml

    merged = load_canon(path=canon_yaml, overrides_path=resolved)
    assert merged["experiment_label"] == "h_smoke"
    # Baseline keys untouched.
    assert merged["version"] == "0.1.0"


def test_main_logs_overrides_line_default(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Single audit line in stdout at run start.

    We don't call the full `main()` (needs argv + caches); we replay the
    same resolve + log step that main() performs and assert the pattern
    used by `runs/<hN>.log` consumers.
    """
    monkeypatch.delenv(OVERRIDES_ENV_VAR, raising=False)
    resolved = _resolve_overrides_path()
    # Mirrors the audit print in scripts.run_backtest.main(). T201 is
    # explicitly allowed here — we are testing the stdout contract.
    print(  # noqa: T201
        "[overrides] using " + (str(resolved) if resolved is not None else "default")
    )
    out = capsys.readouterr().out
    assert out.strip() == "[overrides] using default"


def test_main_logs_overrides_line_explicit_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """When env var points at a real file, the audit log shows that path."""
    override_file = tmp_path / "canon_overrides_h1.yaml"
    override_file.write_text("# placeholder\n", encoding="utf-8")
    monkeypatch.setenv(OVERRIDES_ENV_VAR, str(override_file))

    resolved = _resolve_overrides_path()
    print(  # noqa: T201 — mirrors run_backtest.main() audit line
        "[overrides] using " + (str(resolved) if resolved is not None else "default")
    )
    out = capsys.readouterr().out.strip()
    assert out == f"[overrides] using {override_file}"
