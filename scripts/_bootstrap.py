"""Shared bootstrap for `scripts/*`: load `.env` and resolve typed env values.

Usage at the top of every script:
    from scripts._bootstrap import load_env, require_env, get_env_int

    load_env()
    api_key = require_env("ALPACA_API_KEY")
    rate = get_env_int("FMP_RATE_PER_SEC", default=4)

Loading `.env` here means scripts run from cron, systemd, or a fresh shell
without manual `source .env`. The repo `.env` is gitignored; `.env.example`
documents the variables.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import structlog
from dotenv import load_dotenv

_progress_log = structlog.get_logger("scripts.progress")


def _repo_root() -> Path:
    # scripts/_bootstrap.py -> scripts/ -> <repo>
    return Path(__file__).resolve().parents[1]


def load_env() -> None:
    """Load `.env` from CWD and repo root. CWD takes precedence."""
    # Repo-root .env first; CWD .env may override.
    repo_env = _repo_root() / ".env"
    if repo_env.is_file():
        load_dotenv(repo_env, override=False)
    cwd_env = Path.cwd() / ".env"
    if cwd_env.is_file() and cwd_env != repo_env:
        load_dotenv(cwd_env, override=True)


def require_env(name: str) -> str:
    """Return env value or raise a clear ValueError."""
    value = os.environ.get(name)
    if not value:
        raise ValueError(
            f"missing required env var: {name}. "
            f"Set it in .env (see .env.example) or export it before running."
        )
    return value


def get_env_int(name: str, *, default: int) -> int:
    """Return env value as int, or `default` if unset/blank."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError as e:
        raise ValueError(f"env var {name} is not an integer: {raw!r}") from e


def get_env_str(name: str, *, default: str) -> str:
    """Return env value as str, or `default` if unset/blank."""
    raw = os.environ.get(name)
    return raw if raw is not None and raw.strip() else default


def compute_progress(
    *,
    n_done: int,
    n_total: int,
    n_err: int,
    started_monotonic: float,
    now_monotonic: float | None = None,
) -> dict[str, float | int | None]:
    """Compute progress fields from a monotonic-clock start.

    Pure function; no logging, no side effects — used by `_log_progress` and
    directly unit-tested.
    """
    now = now_monotonic if now_monotonic is not None else time.monotonic()
    elapsed = max(0.0, now - started_monotonic)
    rate = (n_done / elapsed) if elapsed > 0 else 0.0
    remaining = max(0, n_total - n_done)
    eta: float | None = remaining / rate if rate > 0 else None
    return {
        "n_done": n_done,
        "n_total": n_total,
        "n_err": n_err,
        "elapsed_s": round(elapsed, 1),
        "rate_per_sec": round(rate, 2),
        "eta_s": round(eta, 1) if eta is not None else None,
    }


def _log_progress(
    event: str,
    n_done: int,
    n_total: int,
    n_err: int,
    started_monotonic: float,
) -> None:
    """Emit a structured progress log line. Thin wrapper around `compute_progress`."""
    _progress_log.info(
        event,
        **compute_progress(
            n_done=n_done,
            n_total=n_total,
            n_err=n_err,
            started_monotonic=started_monotonic,
        ),
    )
