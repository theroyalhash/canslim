"""C/A gate fail-reason CSV sink (Issue #38 — Phase 4 A4 probe).

Diagnostic-only. When the engine receives a non-``None`` sink, every
``(bar_date, window, symbol, letter, reason, metric_value)`` tuple for
a failed C or A gate evaluation is appended to an open CSV. When the
sink is absent, behaviour is bit-identical to current main \u2014 this is
a strict requirement of the brief (production path must NOT shift).

Design notes
------------

* Streaming write, not in-memory accumulation. Worst-case ~10M rows on
  a Phase 4 IS+OOS run; we open the file lazily on the first row and
  ``flush()`` after each write so a SIGKILL still leaves a valid CSV
  prefix.
* Caller-side instrumentation. We do NOT modify ``evaluate_all`` or
  any gate function. ``scan_candidates`` already reads ``results[-1]``
  on a failed cascade (PR31) \u2014 the sink hook is one extra ``if`` on
  top of that existing branch.
* ``GateResult.value: float | None`` is already populated by the C and
  A gates (see ``canslim.strategy.gates``). The brief asked us to
  parse the metric from the reason string; that is unnecessary \u2014 the
  number is already in the dataclass. The CSV cell is empty when
  ``value is None`` (no-data reasons: ``c.no_quarterly_income``,
  ``a.no_annual_income``, etc.).
* The sink is owned by the caller (``scripts.run_backtest`` opens it
  once per backtest, closes it after both windows). Engine layer is
  read-only with respect to the sink lifecycle.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from types import TracebackType
from typing import IO, Any

# Header pinned by Issue #38. Any change breaks downstream analysis
# scripts; treat as a stable schema.
CSV_HEADER: tuple[str, ...] = (
    "bar_date",
    "window",
    "symbol",
    "letter",
    "reason",
    "metric_value",
)


@dataclass(slots=True)
class CAFailSink:
    """Streaming CSV sink for failed C / A gate evaluations.

    Single-process, single-thread. The engine runs sequentially, so we
    do not need locking; we DO need ``flush()`` per row so a killed
    process still leaves a valid prefix on disk.

    Lifecycle:
        sink = CAFailSink(path)
        sink.open()                       # writes the header
        sink.write(...)                   # called by scan_candidates
        sink.close()                      # idempotent
    """

    path: Path
    rows_written: int = 0
    _fh: IO[str] | None = field(default=None, init=False, repr=False)
    # `csv.writer` is a function returning a private `_csv._writer`
    # type that has no public stub. ``Any`` keeps mypy strict happy
    # without forcing a ``cast`` at every call site.
    _writer: Any = field(default=None, init=False, repr=False)

    def open(self) -> None:
        """Open the file and write the header. Safe to call multiple times.

        Re-opening on a fresh sink object always truncates \u2014 we never
        append to an existing probe CSV because the embedded window
        labels and bar dates would otherwise duplicate across runs.
        """
        if self._fh is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("w", encoding="utf-8", newline="")
        self._writer = csv.writer(self._fh)
        self._writer.writerow(CSV_HEADER)
        self._fh.flush()

    def write(
        self,
        *,
        bar_date: date,
        window: str,
        symbol: str,
        letter: str,
        reason: str,
        metric_value: float | None,
    ) -> None:
        """Append one tuple. Filters non-C / non-A defensively.

        ``metric_value`` is rendered without scientific notation at 6
        decimal places when present, empty cell when ``None``. The
        precision is deliberately tighter than the gate's own
        ``f"{x:.4f}"`` rendering so downstream histograms are not
        re-quantised by the CSV step.
        """
        if letter not in ("C", "A"):
            # Defensive \u2014 the caller in scan_candidates already filters,
            # but this guards against accidental misuse from a future
            # call site.
            return
        if self._writer is None:
            self.open()
        value_str = "" if metric_value is None else f"{metric_value:.6f}"
        self._writer.writerow((bar_date.isoformat(), window, symbol, letter, reason, value_str))
        # Flush per row so an OOM kill / SIGKILL leaves a valid prefix.
        # ``_fh`` is non-None whenever ``_writer`` is non-None (set
        # together in ``open``); the assertion is for the type checker.
        assert self._fh is not None
        self._fh.flush()
        self.rows_written += 1

    def close(self) -> None:
        """Close the underlying file. Idempotent."""
        if self._fh is None:
            return
        self._fh.close()
        self._fh = None
        self._writer = None

    # Context-manager sugar for tests and the CLI wrapper.
    def __enter__(self) -> CAFailSink:
        self.open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


__all__ = ["CSV_HEADER", "CAFailSink"]
