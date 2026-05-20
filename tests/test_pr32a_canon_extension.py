"""PR32a — canon-change tests for the armed-setup parameters.

This PR adds two scalar fields to ``n_gate``:

  * ``setup_window_days: int = 10``
  * ``setup_invalidation_pct: float = 0.08``

The fields are consumed by the Armed Setup Watchdog implemented in
PR32b. This file pins the canon parsing contract so PR32b can read
``canon.n.setup_window_days`` / ``canon.n.setup_invalidation_pct``
without further canon edits.

Tests deliberately exercise both the real ``config/canon.yaml`` (golden
defaults) and synthetic dicts via ``CanonView.from_dict`` (missing-key
loud-failure contract). Override path uses the documented
``overrides_path`` kwarg of ``load_canon`` \u2014 the brief's wording
\"CANSLIM_OVERRIDES env\" refers to the same mechanism's file-driven
form (see ``src/canslim/config.py:load_canon`` docstring).
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from canslim.config import load_canon  # noqa: E402
from canslim.strategy.canon_view import CanonView  # noqa: E402


@pytest.fixture
def real_canon() -> CanonView:
    """Load the on-disk ``config/canon.yaml`` and parse it."""
    return CanonView.from_dict(load_canon())


def test_canon_view_parses_setup_window_days(real_canon: CanonView) -> None:
    """Default on-disk value pinned at 10 trading bars (PR32d reverted PR32c)."""
    assert real_canon.n.setup_window_days == 10


def test_canon_view_parses_setup_invalidation_pct(real_canon: CanonView) -> None:
    """Default on-disk value pinned at 8% below pivot (PR32d reverted PR32c)."""
    assert real_canon.n.setup_invalidation_pct == pytest.approx(0.08)


def test_canon_view_setup_params_are_typed(real_canon: CanonView) -> None:
    """``from_dict`` must coerce to the declared int/float dataclass types.

    A YAML int or float literal would otherwise leak through and break
    arithmetic that assumes a concrete numeric type downstream.
    """
    assert isinstance(real_canon.n.setup_window_days, int)
    assert isinstance(real_canon.n.setup_invalidation_pct, float)
    # And the new fields didn't displace the existing ones.
    assert real_canon.n.lookback_days_52w == 252
    assert real_canon.n.pivot_buffer_pct == pytest.approx(0.001)


def test_canon_view_missing_setup_window_days_raises() -> None:
    """The new key is required \u2014 loud KeyError when absent."""
    canon_dict = load_canon()
    bad = copy.deepcopy(canon_dict)
    del bad["n_gate"]["setup_window_days"]
    with pytest.raises(KeyError, match="setup_window_days"):
        CanonView.from_dict(bad)


def test_canon_view_missing_setup_invalidation_pct_raises() -> None:
    """Same loud-failure contract for the second new key."""
    canon_dict = load_canon()
    bad = copy.deepcopy(canon_dict)
    del bad["n_gate"]["setup_invalidation_pct"]
    with pytest.raises(KeyError, match="setup_invalidation_pct"):
        CanonView.from_dict(bad)


def test_canon_view_override_path_bumps_setup_window_days(tmp_path: Path) -> None:
    """An overrides file targeting the new key must reach ``CanonView``.

    Validates the override mechanism still works on params introduced
    after the original canon. We override ``setup_window_days`` to 15
    via the documented ``overrides_path`` kwarg of ``load_canon``.
    """
    overrides_path = tmp_path / "canon_overrides.yaml"
    overrides_path.write_text(
        yaml.safe_dump(
            {
                "n_gate": {
                    "n1_lookback_days_52w": 252,
                    "n1_max_distance_from_high": 0.15,
                    "n2_pivot_buffer_pct": 0.001,
                    "setup_window_days": 15,
                    "setup_invalidation_pct": 0.08,
                    "patterns": load_canon()["n_gate"]["patterns"],
                }
            }
        )
    )
    merged = load_canon(overrides_path=overrides_path)
    canon = CanonView.from_dict(merged)
    assert canon.n.setup_window_days == 15
    # And the sibling override key is preserved at the override value.
    assert canon.n.setup_invalidation_pct == pytest.approx(0.08)
