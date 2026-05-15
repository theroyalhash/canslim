"""Tests for the run-provenance block builder.

Acceptance for the report block (issue #21 section 2.1):
  1. Block contains all 8 fields.
  2. Git SHA matches `git rev-parse HEAD` from subprocess.
  3. canon.yaml sha256 matches an independently-computed hash.
  4. CLI args echo identical to sys.argv (minus the leading interpreter).
  5. The effective-canon snapshot is valid YAML after round-trip parse.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts._provenance import render_provenance_block  # noqa: E402


@pytest.fixture()
def canon_yaml_path() -> Path:
    return _REPO_ROOT / "config" / "canon.yaml"


@pytest.fixture()
def universe_fixture(tmp_path: Path) -> Path:
    path = tmp_path / "uni.txt"
    path.write_text("AAPL\nMSFT\nGOOG\n", encoding="utf-8")
    return path


def _build_block(
    *,
    canon_yaml_path: Path,
    universe_path: Path,
    argv: list[str],
    overrides_path: Path | None = None,
    canon_dict: dict[str, object] | None = None,
    now: datetime | None = None,
) -> str:
    if canon_dict is None:
        with canon_yaml_path.open("r", encoding="utf-8") as f:
            canon_dict = yaml.safe_load(f)
    return render_provenance_block(
        canon_path=canon_yaml_path,
        canon_dict=canon_dict,
        overrides_path=overrides_path,
        universe_path=universe_path,
        argv=argv,
        repo_root=_REPO_ROOT,
        now=now or datetime(2026, 5, 15, 6, 30, 0, tzinfo=UTC),
    )


def test_block_contains_all_eight_fields(canon_yaml_path: Path, universe_fixture: Path) -> None:
    block = _build_block(
        canon_yaml_path=canon_yaml_path,
        universe_path=universe_fixture,
        argv=["python", "-m", "scripts.run_backtest", "--cache-dir", "data"],
    )
    for needle in (
        "## Run provenance",
        "- Timestamp UTC: 2026-05-15T06:30:00Z",
        "- Git commit: ",
        "- Python: ",
        "- Canon file: ",
        "- Override file: ",
        "- Universe file: ",
        "- CLI args: ",
        "### Effective canon snapshot",
    ):
        assert needle in block, f"missing field {needle!r} in provenance block"


def test_git_sha_matches_rev_parse_head(canon_yaml_path: Path, universe_fixture: Path) -> None:
    expected_sha = (
        subprocess.check_output(  # noqa: S603 — fixed git invocation
            ["git", "-C", str(_REPO_ROOT), "rev-parse", "HEAD"],  # noqa: S607
            stderr=subprocess.DEVNULL,
        )
        .decode("utf-8")
        .strip()
    )
    block = _build_block(
        canon_yaml_path=canon_yaml_path,
        universe_path=universe_fixture,
        argv=["python", "-m", "scripts.run_backtest"],
    )
    assert f"- Git commit: {expected_sha} " in block


def test_canon_sha256_matches_independent_compute(
    canon_yaml_path: Path, universe_fixture: Path
) -> None:
    expected = hashlib.sha256(canon_yaml_path.read_bytes()).hexdigest()
    block = _build_block(
        canon_yaml_path=canon_yaml_path,
        universe_path=universe_fixture,
        argv=["python", "-m", "scripts.run_backtest"],
    )
    assert f"sha256: {expected}" in block


def test_cli_args_echo_matches_sys_argv_pattern(
    canon_yaml_path: Path, universe_fixture: Path
) -> None:
    argv = [
        "python",
        "-m",
        "scripts.run_backtest",
        "--cache-dir",
        "data",
        "--is-start",
        "2016-01-04",
        "--is-end",
        "2022-12-31",
    ]
    block = _build_block(
        canon_yaml_path=canon_yaml_path,
        universe_path=universe_fixture,
        argv=argv,
    )
    # `_cli_echo` drops argv[0] and prepends a canonical invocation prefix.
    expected_args = " ".join(argv[1:])
    assert f"- CLI args: python -m scripts.run_backtest {expected_args}" in block


def test_effective_canon_snapshot_round_trips_through_yaml(
    canon_yaml_path: Path, universe_fixture: Path
) -> None:
    """Strip the leading 4-space indent and feed the snapshot back through
    `yaml.safe_load`. Output must be a non-empty mapping (truncated dump
    appends a `# ... truncated` comment line; yaml ignores it)."""
    block = _build_block(
        canon_yaml_path=canon_yaml_path,
        universe_path=universe_fixture,
        argv=["python", "-m", "scripts.run_backtest"],
    )
    # Extract the snapshot block (everything after the snapshot header).
    marker = "### Effective canon snapshot\n\n"
    assert marker in block
    snapshot_indented = block.split(marker, 1)[1]
    # Strip the leading 4-space indent on each line.
    raw = "\n".join(
        line[4:] if line.startswith("    ") else line for line in snapshot_indented.splitlines()
    )
    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)
    assert parsed  # non-empty
