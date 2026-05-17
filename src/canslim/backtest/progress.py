"""Backtest progress logging — minimal stdout reporter.

The engine main loop is opaque under nohup: a 5706-symbol universe over
~1130 trading days can spend hours inside a single window with no
output. This module emits flushed stdout lines so `tail -f stdout.txt`
can distinguish "engine making progress" from "engine hung".

Design constraints (PR30):
  * `print(..., flush=True)` only — no logging framework.
  * Off by default. Activates only when EngineConfig sets a non-empty
    `window_name` AND a positive `progress_every`. Existing engine tests
    that build a bare EngineConfig keep their silent stdout.
  * ETA is linear extrapolation: `elapsed * (total - i) / i`. Good
    enough for "is this still alive" sanity. Not a forecasting model.
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from datetime import date

_SECONDS_PER_HOUR = 3600
_SECONDS_PER_MINUTE = 60


def _format_duration(seconds: float) -> str:
    """Format a non-negative duration as `HHhMMm` or `MMmSSs`.

    >>> _format_duration(0)
    '00m00s'
    >>> _format_duration(8 * 60 + 42)
    '08m42s'
    >>> _format_duration(72 * 60)
    '01h12m'
    """
    s = max(0, int(seconds))
    if s >= _SECONDS_PER_HOUR:
        h = s // _SECONDS_PER_HOUR
        m = (s % _SECONDS_PER_HOUR) // _SECONDS_PER_MINUTE
        return f"{h:02d}h{m:02d}m"
    m = s // _SECONDS_PER_MINUTE
    sec = s % _SECONDS_PER_MINUTE
    return f"{m:02d}m{sec:02d}s"


@dataclass(slots=True)
class ProgressReporter:
    """Stateful per-window progress logger.

    Lifecycle: `start_banner()` once, `maybe_log(i, ...)` every bar,
    `end_banner()` once. `i` is 1-based: 1..total_bars.
    """

    window_name: str
    total_bars: int
    progress_every: int
    start_time: float = field(default_factory=time.monotonic)
    _last_logged_bar: int = 0

    @property
    def enabled(self) -> bool:
        """The reporter is a no-op unless both name and cadence are set."""
        return bool(self.window_name) and self.progress_every > 0 and self.total_bars > 0

    def start_banner(self, start_date: date, end_date: date) -> None:
        """Print the window-start banner. No-op when disabled."""
        if not self.enabled:
            return
        print(  # noqa: T201 — intentional stdout for nohup tail -f visibility
            f"=== Starting window {self.window_name}: "
            f"{start_date.isoformat()} -> {end_date.isoformat()} "
            f"({self.total_bars} trading days) ===",
            flush=True,
        )

    def maybe_log(self, bar_idx: int, *, n_positions: int, n_candidates: int) -> None:
        """Emit a progress line every `progress_every` bars (and at the end).

        `bar_idx` is 1-based. Always fires for the final bar so the user
        sees 100% before the end banner.
        """
        if not self.enabled:
            return
        is_last = bar_idx >= self.total_bars
        due = (bar_idx - self._last_logged_bar) >= self.progress_every
        if not (due or is_last):
            return
        self._last_logged_bar = bar_idx
        elapsed = time.monotonic() - self.start_time
        pct = 100.0 * bar_idx / self.total_bars
        # Linear ETA. `bar_idx >= 1` here so no division by zero.
        eta = elapsed * (self.total_bars - bar_idx) / bar_idx
        print(  # noqa: T201 — intentional stdout for nohup tail -f visibility
            f"[window={self.window_name} bar={bar_idx}/{self.total_bars} "
            f"({pct:.1f}%) elapsed={_format_duration(elapsed)} "
            f"eta={_format_duration(eta)} "
            f"positions={n_positions} candidates={n_candidates}]",
            flush=True,
        )

    def end_banner(self, *, n_trades: int, final_equity: float) -> None:
        """Print the window-end banner. No-op when disabled."""
        if not self.enabled:
            return
        elapsed = time.monotonic() - self.start_time
        print(  # noqa: T201 — intentional stdout for nohup tail -f visibility
            f"=== Finished window {self.window_name} in "
            f"{_format_duration(elapsed)}: trades={n_trades}, "
            f"final_equity={final_equity:.2f} ===",
            flush=True,
        )


# Explicit flush of stdout buffer in case the embedding process has line
# buffering disabled. Caller is expected to use `print(..., flush=True)`
# inside the reporter, but this helper lets the engine force a flush at
# checkpoint boundaries if needed.
def flush_stdout() -> None:
    """Force-flush stdout. Cheap; safe to call repeatedly."""
    sys.stdout.flush()


__all__ = ["ProgressReporter", "flush_stdout"]
