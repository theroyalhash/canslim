"""Progress-logging tests for the backtest engine (PR30).

The engine main loop was opaque under nohup before this PR. We add a
small `ProgressReporter` and wire it into `run_engine`. Tests here:

  1. Unit-level: format / cadence / disabled-by-default semantics of
     `ProgressReporter` directly. No engine involved.
  2. Integration: build a tiny in-memory bars cache (SPY + AAPL, 12
     bars each), invoke `run_engine` for real, capture stdout via
     `capsys`, and assert the banners + at least one progress line
     show up with the expected token markers. The engine never makes
     it past the 252-bar warmup gate, so we never need a fundamentals
     cache — the loop itself still runs `_step` for every bar and the
     reporter still fires.
  3. Negative: with `window_name=\"\"` (the default) the reporter is a
     no-op even when `progress_every>0`. Existing engine callers stay
     silent.
"""

from __future__ import annotations

import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from canslim.backtest.engine import EngineConfig, run_engine  # noqa: E402
from canslim.backtest.progress import ProgressReporter, _format_duration  # noqa: E402
from canslim.config import load_canon  # noqa: E402
from canslim.data.bars import BARS_COLUMNS, write_bars  # noqa: E402
from canslim.strategy.canon_view import CanonView  # noqa: E402

# ---------------------------------------------------------------------------
# Unit tests — ProgressReporter in isolation
# ---------------------------------------------------------------------------


def test_format_duration_under_one_hour() -> None:
    assert _format_duration(0) == "00m00s"
    assert _format_duration(8 * 60 + 42) == "08m42s"
    assert _format_duration(59 * 60 + 59) == "59m59s"


def test_format_duration_over_one_hour() -> None:
    assert _format_duration(72 * 60) == "01h12m"
    assert _format_duration(3 * 3600 + 30 * 60) == "03h30m"


def test_format_duration_clamps_negative() -> None:
    # Linear ETA can momentarily go negative under wall-clock jitter; we
    # clamp instead of erroring out so the log line still prints.
    assert _format_duration(-5) == "00m00s"


def test_reporter_disabled_when_window_empty(capsys: pytest.CaptureFixture[str]) -> None:
    r = ProgressReporter(window_name="", total_bars=10, progress_every=1)
    assert r.enabled is False
    r.start_banner(date(2024, 1, 1), date(2024, 1, 12))
    r.maybe_log(5, n_positions=0, n_candidates=0)
    r.end_banner(n_trades=0, final_equity=100_000.0)
    captured = capsys.readouterr()
    assert captured.out == ""


def test_reporter_disabled_when_progress_every_zero(capsys: pytest.CaptureFixture[str]) -> None:
    r = ProgressReporter(window_name="IS", total_bars=10, progress_every=0)
    assert r.enabled is False
    r.start_banner(date(2024, 1, 1), date(2024, 1, 12))
    r.maybe_log(5, n_positions=0, n_candidates=0)
    r.end_banner(n_trades=0, final_equity=100_000.0)
    captured = capsys.readouterr()
    assert captured.out == ""


def test_reporter_logs_at_cadence_and_final_bar(capsys: pytest.CaptureFixture[str]) -> None:
    r = ProgressReporter(window_name="IS", total_bars=10, progress_every=3)
    r.start_banner(date(2024, 1, 1), date(2024, 1, 12))
    for i in range(1, 11):
        r.maybe_log(i, n_positions=i % 4, n_candidates=2 * i)
    r.end_banner(n_trades=7, final_equity=110_500.25)

    out = capsys.readouterr().out
    # Banners.
    assert "=== Starting window IS: 2024-01-01 -> 2024-01-12 (10 trading days) ===" in out
    assert re.search(
        r"=== Finished window IS in \d{2}[hm]\d{2}[ms]: " r"trades=7, final_equity=110500\.25 ===",
        out,
    )

    # Progress lines: cadence=3 fires at 3, 6, 9; final bar 10 also fires.
    # Earlier bars (1,2,4,5,7,8) should NOT have their own progress line.
    progress_lines = [line for line in out.splitlines() if line.startswith("[window=IS")]
    assert len(progress_lines) == 4, f"expected 4 progress lines, got: {progress_lines}"
    bars = [int(re.search(r"bar=(\d+)/", line).group(1)) for line in progress_lines]  # type: ignore[union-attr]
    assert bars == [3, 6, 9, 10]


def test_reporter_progress_line_format(capsys: pytest.CaptureFixture[str]) -> None:
    r = ProgressReporter(window_name="OOS", total_bars=100, progress_every=20)
    # Force a deterministic elapsed by rewinding the start time.
    r.start_time = time.monotonic() - 60.0  # ~60s already "elapsed"
    r.maybe_log(20, n_positions=3, n_candidates=12)
    out = capsys.readouterr().out.strip()
    # Required tokens per the brief's reference format.
    assert "window=OOS" in out
    assert "bar=20/100" in out
    assert "(20.0%)" in out
    assert "positions=3" in out
    assert "candidates=12" in out
    # elapsed = ~01m00s give-or-take; eta = elapsed * 80 / 20 = 4 * elapsed.
    assert re.search(r"elapsed=\d{2}m\d{2}s", out)
    assert re.search(r"eta=\d{2}m\d{2}s", out)


def test_reporter_eta_decreases_over_time(capsys: pytest.CaptureFixture[str]) -> None:
    """Sanity: linear-ETA shrinks as bars complete (with a tolerance)."""
    r = ProgressReporter(window_name="IS", total_bars=100, progress_every=10)
    r.start_time = time.monotonic() - 10.0

    etas: list[float] = []
    for i in (10, 50, 90):
        r._last_logged_bar = 0  # force log every call
        r.maybe_log(i, n_positions=0, n_candidates=0)
        out = capsys.readouterr().out
        m = re.search(r"eta=(\d{2})([hm])(\d{2})([ms])", out)
        assert m is not None, f"no eta token in {out!r}"
        eta_seconds = int(m.group(1)) * (3600 if m.group(2) == "h" else 60) + int(m.group(3))
        etas.append(float(eta_seconds))

    assert etas[0] > etas[1] > etas[2], f"ETA should monotonically shrink, got {etas}"


# ---------------------------------------------------------------------------
# Integration — real engine on a tiny in-memory universe
# ---------------------------------------------------------------------------


def _build_synthetic_bars(start: date, n_days: int, base_price: float) -> pl.DataFrame:
    """Build a minimal weekday-only bar frame with the canonical schema.

    All columns required by `BARS_COLUMNS` are populated. Prices walk
    slowly so M-gate machinery has finite (non-NaN-free) inputs. We
    intentionally stay below the 252-bar warmup gate so the engine
    never tries to load fundamentals.
    """
    rows: list[dict[str, object]] = []
    d = start
    price = base_price
    while len(rows) < n_days:
        # Weekday-only — keeps the calendar aligned with NYSE-ish.
        if d.weekday() < 5:
            rows.append(
                {
                    "bar_date": d,
                    "open": price,
                    "high": price * 1.01,
                    "low": price * 0.99,
                    "close": price * 1.005,
                    "volume": 1_000_000,
                    "trade_count": 5_000,
                    "vwap": price,
                }
            )
            price *= 1.001
        d += timedelta(days=1)
    return pl.DataFrame(rows, schema=BARS_COLUMNS)


@pytest.fixture
def tiny_cache(tmp_path: Path) -> Path:
    """Build a `bars/` parquet cache with SPY + AAPL, 12 weekday bars."""
    start = date(2024, 1, 2)
    spy = _build_synthetic_bars(start, n_days=12, base_price=400.0)
    aapl = _build_synthetic_bars(start, n_days=12, base_price=150.0)
    write_bars(tmp_path, "SPY", spy)
    write_bars(tmp_path, "AAPL", aapl)
    return tmp_path


def _make_config(
    cache_dir: Path,
    *,
    window_name: str,
    progress_every: int,
) -> EngineConfig:
    canon = CanonView.from_dict(load_canon())
    return EngineConfig(
        cache_dir=cache_dir,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 19),  # ~12 weekdays inside this range
        starting_equity=100_000.0,
        canon=canon,
        symbols=["AAPL"],
        window_name=window_name,
        progress_every=progress_every,
    )


def test_engine_emits_progress_when_enabled(
    tiny_cache: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Real `run_engine` on 12 bars must print banner+progress+banner."""
    cfg = _make_config(tiny_cache, window_name="IS", progress_every=3)
    portfolio, equity_curve, _audit = run_engine(cfg)
    # Sanity on engine outcome itself: warmup gate means zero trades.
    assert portfolio.n_open() == 0
    assert len(portfolio.closed_trades) == 0
    assert len(equity_curve) > 0

    out = capsys.readouterr().out
    assert "=== Starting window IS:" in out
    assert "trading days) ===" in out
    progress_lines = [line for line in out.splitlines() if line.startswith("[window=IS")]
    assert len(progress_lines) >= 1, f"no progress lines in stdout:\n{out}"
    # Every progress line must carry the documented tokens.
    for line in progress_lines:
        assert "bar=" in line
        assert "elapsed=" in line
        assert "eta=" in line
        assert "positions=" in line
        assert "candidates=" in line
    assert "=== Finished window IS in" in out


def test_engine_silent_by_default(tiny_cache: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Default EngineConfig (no window_name / progress_every) emits nothing."""
    canon = CanonView.from_dict(load_canon())
    cfg = EngineConfig(
        cache_dir=tiny_cache,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 19),
        starting_equity=100_000.0,
        canon=canon,
        symbols=["AAPL"],
        # window_name / progress_every left at their dataclass defaults.
    )
    run_engine(cfg)
    out = capsys.readouterr().out
    assert "=== Starting window" not in out
    assert "[window=" not in out


def test_engine_silent_when_progress_every_zero(
    tiny_cache: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Explicit `progress_every=0` disables the logger even with a window name."""
    cfg = _make_config(tiny_cache, window_name="IS", progress_every=0)
    run_engine(cfg)
    out = capsys.readouterr().out
    assert "=== Starting window" not in out
    assert "[window=" not in out


# ---------------------------------------------------------------------------
# CLI surface — argparse contract for --progress-every
# ---------------------------------------------------------------------------


def test_cli_progress_every_default_is_20() -> None:
    from scripts.run_backtest import _parse_args  # local import to avoid module init cost

    args = _parse_args(
        [
            "--cache-dir",
            "data",
            "--universe",
            "data/uni.txt",
            "--is-start",
            "2016-01-04",
            "--is-end",
            "2022-12-31",
            "--embargo-start",
            "2023-01-01",
            "--embargo-end",
            "2023-01-31",
            "--oos-start",
            "2023-02-01",
            "--oos-end",
            "2026-05-11",
            "--report-out",
            "runs/x.md",
        ]
    )
    assert args.progress_every == 20


def test_cli_progress_every_accepts_custom_value() -> None:
    from scripts.run_backtest import _parse_args

    args = _parse_args(
        [
            "--cache-dir",
            "data",
            "--universe",
            "data/uni.txt",
            "--is-start",
            "2016-01-04",
            "--is-end",
            "2022-12-31",
            "--embargo-start",
            "2023-01-01",
            "--embargo-end",
            "2023-01-31",
            "--oos-start",
            "2023-02-01",
            "--oos-end",
            "2026-05-11",
            "--report-out",
            "runs/x.md",
            "--progress-every",
            "5",
        ]
    )
    assert args.progress_every == 5
