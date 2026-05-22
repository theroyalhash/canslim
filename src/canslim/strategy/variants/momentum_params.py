"""Momentum parameter dataclasses + YAML loader (Issue #56).

Lives in a sibling module so ``momentum.py`` (the strategy class
proper) stays below the project simplicity-law 400-line ceiling. Importers
should always go via the re-export in ``momentum.py``:

    from canslim.strategy.variants.momentum import MomentumParams

The functions below are kept package-private (single leading
underscore) — callers should not depend on them; the public surface
is ``MomentumParams.from_yaml``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from canslim.strategy.variants.momentum_regime import MomentumRegimeParams

_DEFAULT_PARAMS_PATH = Path(__file__).resolve().parents[3] / "config" / "variants" / "momentum.yaml"


@dataclass(frozen=True, slots=True)
class MomentumExitParams:
    """Stage 2 (Issue #56) — ATR trailing stop knobs.

    * ``exit_mode='atr_trail'`` enables the ATR-based exit cascade
      (initial 2xATR stop, unlocked 2.5xATR trail under high-water at
      +1R, 15% hard floor). ``'be_after_1r'`` falls back to the
      PR50 breakeven-after-1R behaviour (backwards compatible).
    * Thresholds below are textbook Tharp / Minervini defaults; we
      explicitly do NOT tune them to the PR55 OOS window to keep
      Issue #56 §Mitigation overfit honest.
    """

    exit_mode: str = "atr_trail"
    atr_trail_multiplier: float = 2.5
    atr_trail_unlock_at_r: float = 1.0
    initial_stop_atr_multiplier: float = 2.0
    hard_stop_pct: float = 0.15


@dataclass(frozen=True, slots=True)
class MomentumSectorParams:
    """Stage 3 (Issue #56) — sector concentration knobs.

    Maps to GICS Industry Group via the static ``universe.parquet``
    ``industry`` column populated at builder time. ``None`` disables
    the limit entirely (PR55 baseline).
    """

    max_per_sector_group: int | None = 2


@dataclass(frozen=True, slots=True)
class MomentumParams:
    """Pure-Momentum tuning surface (Issue #47 §1, extended in #56)."""

    # Liquidity floor — matches SEPA's T-template default so the two
    # variants compete on equivalent universes.
    dollar_volume_min: float = 5_000_000.0
    # 12-1 momentum needs ~252 trading days of history.
    min_history_bars: int = 252
    # When False, the MOM gate degenerates to "mom_12_1 > 0". Used by
    # tests to assert the gate fires without the precomputed cache.
    use_p90_threshold: bool = True
    # PR56 nested configs — see the dataclasses above.
    regime: MomentumRegimeParams = field(default_factory=MomentumRegimeParams)
    exit_: MomentumExitParams = field(default_factory=MomentumExitParams)
    sector: MomentumSectorParams = field(default_factory=MomentumSectorParams)

    @classmethod
    def from_yaml(cls, path: Path | None = None) -> MomentumParams:
        """Load params from YAML; missing file -> dataclass defaults.

        Partial overrides are tolerated (any missing key falls back
        to the dataclass default). Used by
        ``scripts/run_backtest.py`` when ``--strategy-variant=momentum``.
        """
        target = path if path is not None else _DEFAULT_PARAMS_PATH
        if not target.is_file():
            return cls()
        with target.open(encoding="utf-8") as fh:
            raw: dict[str, Any] = yaml.safe_load(fh) or {}
        return cls(
            dollar_volume_min=float(raw.get("dollar_volume_min", cls().dollar_volume_min)),
            min_history_bars=int(raw.get("min_history_bars", cls().min_history_bars)),
            use_p90_threshold=bool(raw.get("use_p90_threshold", cls().use_p90_threshold)),
            regime=_regime_from_dict(raw.get("regime") or {}),
            exit_=_exit_from_dict(raw.get("exit") or {}),
            sector=_sector_from_dict(raw.get("sector") or {}),
        )


def _opt_float(raw: dict[str, Any], key: str, default: float | None) -> float | None:
    """Read an optional float from a YAML dict.

    Yields ``None`` only when the YAML explicitly sets the key to a
    None / null sentinel (so the operator can disable VIX or breadth
    by writing ``vix_max: null``). Missing key -> dataclass default.
    """
    if key not in raw:
        return default
    value = raw[key]
    return None if value is None else float(value)


def _regime_from_dict(raw: dict[str, Any]) -> MomentumRegimeParams:
    defaults = MomentumRegimeParams()
    return MomentumRegimeParams(
        m_regime_strict=bool(raw.get("m_regime_strict", defaults.m_regime_strict)),
        spy_above_ma200=bool(raw.get("spy_above_ma200", defaults.spy_above_ma200)),
        spy_ma50_above_ma200=bool(raw.get("spy_ma50_above_ma200", defaults.spy_ma50_above_ma200)),
        vix_max=_opt_float(raw, "vix_max", defaults.vix_max),
        breadth_min=_opt_float(raw, "breadth_min", defaults.breadth_min),
        behavior_when_off=str(raw.get("behavior_when_off", defaults.behavior_when_off)),
    )


def _exit_from_dict(raw: dict[str, Any]) -> MomentumExitParams:
    defaults = MomentumExitParams()
    return MomentumExitParams(
        exit_mode=str(raw.get("exit_mode", defaults.exit_mode)),
        atr_trail_multiplier=float(raw.get("atr_trail_multiplier", defaults.atr_trail_multiplier)),
        atr_trail_unlock_at_r=float(
            raw.get("atr_trail_unlock_at_r", defaults.atr_trail_unlock_at_r)
        ),
        initial_stop_atr_multiplier=float(
            raw.get("initial_stop_atr_multiplier", defaults.initial_stop_atr_multiplier)
        ),
        hard_stop_pct=float(raw.get("hard_stop_pct", defaults.hard_stop_pct)),
    )


def _sector_from_dict(raw: dict[str, Any]) -> MomentumSectorParams:
    defaults = MomentumSectorParams()
    raw_max = raw.get("max_per_sector_group", defaults.max_per_sector_group)
    return MomentumSectorParams(
        max_per_sector_group=(None if raw_max is None else int(raw_max)),
    )


__all__ = [
    "MomentumExitParams",
    "MomentumParams",
    "MomentumSectorParams",
]
