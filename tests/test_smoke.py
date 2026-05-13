"""Smoke tests — Phase 1 GATE.

Goal: prove the package imports, canon.yaml loads and validates,
and stub signatures hold. No business logic exercised.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import canslim
from canslim.backtest import metrics
from canslim.config import load_canon
from canslim.portfolio import sizing


def test_package_version() -> None:
    assert canslim.__version__ == "0.1.0"


def test_canon_yaml_loads() -> None:
    canon = load_canon()
    assert canon["version"] == "1.0.0"
    # Sanity-check a handful of book-canonical values.
    assert canon["c_gate"]["c1_min_eps_yoy_growth"] == 0.25
    assert canon["a_gate"]["a3_min_roe"] == 0.17
    assert canon["s_gate"]["s1_breakout_volume_multiplier"] == 1.40
    assert canon["l_gate"]["l1_rs_entry_threshold"] == 85
    assert canon["m_gate"]["m1_spy_sma_period"] == 200
    assert canon["m_gate"]["m2_dd_threshold"] == 6
    assert canon["sizing"]["position_size_pct"] == 0.15
    assert canon["sizing"]["max_open_positions"] == 6
    assert canon["exits"]["e1_hard_stop_pct"] == -0.07
    assert canon["pyramiding"]["initial_tranche_pct"] == 0.50


def test_canon_yaml_path_resolved() -> None:
    # Sanity: file exists where loader expects it.
    canon_path = Path(__file__).resolve().parents[1] / "config" / "canon.yaml"
    assert canon_path.is_file()


def test_position_sizing_canon() -> None:
    # 15% canon size on $10k locked = $1500 per position.
    assert sizing.position_size_usd(10_000.0, 0.15) == pytest.approx(1500.0)


def test_position_sizing_rejects_bad_inputs() -> None:
    with pytest.raises(ValueError):
        sizing.position_size_usd(-1.0)
    with pytest.raises(ValueError):
        sizing.position_size_usd(1000.0, 0.0)
    with pytest.raises(ValueError):
        sizing.position_size_usd(1000.0, 1.5)


def test_calmar_basic() -> None:
    assert metrics.calmar(0.30, -0.15) == pytest.approx(2.0)
    assert metrics.calmar(0.30, 0.0) == float("inf")
