"""Tests for the progress helper in `scripts/_bootstrap.py`.

Issue #5 acceptance: rate + ETA fields must be present on every progress log.
We test `compute_progress` directly so the math is verified without spinning
up live event loops or mocking the structlog sink.
"""

from __future__ import annotations

import pytest
from scripts._bootstrap import compute_progress


def test_compute_progress_basic_rate_and_eta() -> None:
    out = compute_progress(
        n_done=100,
        n_total=1000,
        n_err=2,
        started_monotonic=0.0,
        now_monotonic=10.0,
    )
    # 100 done in 10s -> 10/s; 900 remaining -> 90s ETA.
    assert out["n_done"] == 100
    assert out["n_total"] == 1000
    assert out["n_err"] == 2
    assert out["elapsed_s"] == 10.0
    assert out["rate_per_sec"] == pytest.approx(10.0)
    assert out["eta_s"] == pytest.approx(90.0)


def test_compute_progress_zero_elapsed_no_eta() -> None:
    out = compute_progress(
        n_done=10, n_total=100, n_err=0, started_monotonic=5.0, now_monotonic=5.0
    )
    assert out["rate_per_sec"] == 0.0
    assert out["eta_s"] is None


def test_compute_progress_done_equals_total_zero_eta() -> None:
    out = compute_progress(
        n_done=100, n_total=100, n_err=0, started_monotonic=0.0, now_monotonic=10.0
    )
    # All done; remaining=0; ETA must be 0.
    assert out["eta_s"] == 0.0


def test_compute_progress_overcount_is_capped() -> None:
    # If n_done somehow exceeds n_total (shouldn't happen, but guard the math),
    # remaining clamps to 0 and ETA stays 0.
    out = compute_progress(
        n_done=120, n_total=100, n_err=0, started_monotonic=0.0, now_monotonic=10.0
    )
    assert out["eta_s"] == 0.0


def test_compute_progress_negative_elapsed_treated_as_zero() -> None:
    # Defensive: clock skew should not produce a negative elapsed.
    out = compute_progress(
        n_done=50, n_total=100, n_err=0, started_monotonic=20.0, now_monotonic=10.0
    )
    assert out["elapsed_s"] == 0.0
    assert out["rate_per_sec"] == 0.0
    assert out["eta_s"] is None
