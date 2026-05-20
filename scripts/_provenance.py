"""Run provenance block builder for backtest reports.

The block goes at the top of every `--report-out` markdown file so each
report is self-auditing: a reader can reconstruct exactly which canon /
overrides / universe / git state produced the numbers below.

This is a small, pure helper. Side-effects are limited to:
  - subprocess call to `git rev-parse HEAD` + `git status --porcelain`
  - hashlib over file contents (canon, override, universe)

No network, no env var reads beyond what `os.environ` already has.

Test surface: `tests/test_run_provenance.py` asserts every field is
present, the git SHA matches `git rev-parse HEAD`, the canon sha256
matches an independent compute, and the effective canon snapshot parses
back as valid YAML.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

_EFFECTIVE_SNAPSHOT_MAX_LINES = 60


def _sha256_of_file(path: Path) -> str:
    """SHA-256 of a file's bytes. Caller has already verified the file exists."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _git_head_sha_and_clean(repo_root: Path) -> tuple[str, bool]:
    """Return (full SHA of HEAD, working tree clean).

    Falls back to ('unknown', False) if `git` is unavailable or the repo
    is in an unusual state. We want a report to render even from a
    detached / shallow / non-git checkout (e.g. CI image without .git);
    the reader will see 'unknown' and know to investigate.
    """
    try:
        # Git invocation with a fixed argument list (no shell, no user input).
        # S603/S607 acknowledged: argv is hardcoded and `git` resolution via
        # PATH is the standard convention for dev tooling.
        sha = (
            subprocess.check_output(  # noqa: S603
                ["git", "-C", str(repo_root), "rev-parse", "HEAD"],  # noqa: S607
                stderr=subprocess.DEVNULL,
            )
            .decode("utf-8")
            .strip()
        )
        status = subprocess.check_output(  # noqa: S603
            ["git", "-C", str(repo_root), "status", "--porcelain"],  # noqa: S607
            stderr=subprocess.DEVNULL,
        ).decode("utf-8")
        return sha, status.strip() == ""
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown", False


def _universe_count(universe_path: Path) -> int:
    """Line count, ignoring blanks."""
    with universe_path.open("r", encoding="utf-8") as f:
        return sum(1 for line in f if line.strip())


def _effective_canon_yaml_dump(canon_dict: dict[str, Any]) -> str:
    """YAML-dump the merged canon dict, truncated to ~60 lines for the report.

    We do not promise the dump round-trips back to bit-identical input
    (PyYAML reorders keys alphabetically by default). It is a *summary*,
    not a serialization \u2014 the canon + override sha256 hashes above
    provide the bit-exact provenance.
    """
    text = yaml.safe_dump(canon_dict, sort_keys=True, default_flow_style=False)
    lines = text.splitlines()
    if len(lines) <= _EFFECTIVE_SNAPSHOT_MAX_LINES:
        return text.rstrip() + "\n"
    head = lines[:_EFFECTIVE_SNAPSHOT_MAX_LINES]
    head.append(
        f"# ... truncated to {_EFFECTIVE_SNAPSHOT_MAX_LINES} of {len(lines)} lines; "
        "full file content hashed above"
    )
    return "\n".join(head) + "\n"


def _cli_echo(argv: list[str]) -> str:
    """Reconstruct the invocation line for the report.

    `sys.argv[0]` may be the module path; we normalise to the canonical
    `python -m scripts.run_backtest` plus the rest.
    """
    args = argv[1:]
    return "python -m scripts.run_backtest " + " ".join(args)


def render_provenance_block(
    *,
    canon_path: Path,
    canon_dict: dict[str, Any],
    overrides_path: Path | None,
    universe_path: Path,
    argv: list[str] | None = None,
    repo_root: Path | None = None,
    now: datetime | None = None,
    strategy_variant: str | None = None,
) -> str:
    """Build the Markdown provenance block for a backtest report.

    All arguments are explicit so tests can drive deterministic input.

    Args:
      canon_path: path to `config/canon.yaml` (already verified to exist).
      canon_dict: merged canon (post-override). Used for the snapshot.
      overrides_path: path passed to `load_canon` (None if default).
      universe_path: universe txt file.
      argv: `sys.argv`-like list; defaults to `sys.argv`.
      repo_root: project root for git lookup; defaults to two parents up.
      now: UTC timestamp; defaults to `datetime.now(UTC)`.

    Returns:
      A Markdown chunk ending with two newlines so the next section starts
      cleanly.
    """
    if argv is None:
        argv = sys.argv
    if repo_root is None:
        repo_root = Path(__file__).resolve().parents[1]
    if now is None:
        now = datetime.now(UTC)

    canon_sha = _sha256_of_file(canon_path)
    if overrides_path is not None:
        override_sha = _sha256_of_file(overrides_path)
        override_field = f"{overrides_path} (sha256: {override_sha})"
    else:
        override_field = 'default (sha256: "n/a")'

    universe_sha = _sha256_of_file(universe_path)
    universe_count = _universe_count(universe_path)
    git_sha, git_clean = _git_head_sha_and_clean(repo_root)
    py_version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"

    snapshot = _effective_canon_yaml_dump(canon_dict)
    snapshot_indented = "\n".join("    " + ln for ln in snapshot.splitlines())

    # Issue #44 Gap 1 — strategy variant provenance. Only emitted
    # when explicitly passed, so reports generated before PR44 are
    # bit-identical when re-rendered with the default args.
    variant_line = (
        f"- Strategy variant: {strategy_variant}\n"
        if strategy_variant is not None
        else ""
    )
    return (
        "## Run provenance\n\n"
        f"- Timestamp UTC: {now.strftime('%Y-%m-%dT%H:%M:%SZ')}\n"
        f"- Git commit: {git_sha} (clean={str(git_clean).lower()})\n"
        f"- Python: {py_version}\n"
        f"- Canon file: {canon_path} (sha256: {canon_sha})\n"
        f"- Override file: {override_field}\n"
        f"- Universe file: {universe_path} "
        f"(count={universe_count}, sha256: {universe_sha})\n"
        f"{variant_line}"
        f"- CLI args: {_cli_echo(argv)}\n\n"
        "### Effective canon snapshot\n\n"
        f"{snapshot_indented}\n\n"
    )


__all__ = [
    "render_provenance_block",
]
