"""Typed read-only view over `canon.yaml`.

The raw `load_canon()` dict is `dict[str, Any]` which would scatter
`cast(float, canon["..."])` across every gate evaluator. This module
provides a single typed adapter so the rest of the strategy / backtest
package can rely on attribute access with concrete dtypes.

Only fields actually consumed by PR13 are surfaced here. Adding a new
canon field used by code goes through this view — never reach into the
raw dict from a gate or the engine directly.

`canon.yaml` is the source of truth (per owner's RETRACT in PR13). Any
mismatch between this view and the YAML is a bug HERE, not in canon.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class _CGate:
    min_eps_yoy_growth: float
    require_acceleration: bool


@dataclass(frozen=True, slots=True)
class _AGate:
    """A-gate canon fields.

    O'Neill exception clause (PR15) lives on two additional fields:

      - `max_negative_years_in_5y`: when > 0, switches A1 to the 5-year
        window with at most N negative years allowed. When 0 (canon
        default), `require_all_positive` applies as in PR13.
      - `require_recent_high_year`: only meaningful in exception mode; if
        True, the most recent fiscal year EPS must be the highest of the
        last 5 years.

    Semantics: when `max_negative_years_in_5y > 0`, `require_all_positive`
    is intentionally ignored. This is by design — the exception clause IS
    the replacement policy. See `docs/canon-changes.md` and the docstring
    on `canslim.data.fundamentals.evaluate_a1_o_neill` for the source.
    """

    min_eps_cagr_3y: float
    require_all_positive: bool
    min_ttm_eps_yoy: float
    min_roe: float
    roe_fallback_to_ratios: bool
    # PR15 additive overrides. Defaults = literal canon (no exception clause).
    max_negative_years_in_5y: int = 0
    require_recent_high_year: bool = False


@dataclass(frozen=True, slots=True)
class _NGate:
    lookback_days_52w: int
    max_distance_from_high: float
    pivot_buffer_pct: float


@dataclass(frozen=True, slots=True)
class _SGate:
    breakout_volume_multiplier: float


@dataclass(frozen=True, slots=True)
class _LGate:
    rs_universe_threshold: int
    rs_entry_threshold: int
    weight_3m: float
    weight_6m: float
    weight_9m: float
    weight_12m: float
    rs_line_new_high_lookback_days: int
    gics_top_sectors: int
    sector_lookback_days_6m: int


@dataclass(frozen=True, slots=True)
class _IGate:
    ad_window_days: int
    ad_min_ratio: float


@dataclass(frozen=True, slots=True)
class _MGate:
    spy_sma_period: int
    exit_buffer: float
    dd_window_days: int
    dd_threshold: int
    dd_min_drop: float


@dataclass(frozen=True, slots=True)
class _UniverseGate:
    """Universe numeric filters applied PIT in engine."""

    min_market_cap_usd: float
    min_price_usd: float
    min_avg_daily_dollar_volume_50d_usd: float
    min_avg_daily_shares_50d: float
    min_months_since_ipo: int


@dataclass(frozen=True, slots=True)
class _Sizing:
    position_size_pct: float
    max_open_positions: int


@dataclass(frozen=True, slots=True)
class _Pyramiding:
    initial_tranche_pct: float
    add1_pct: float
    add1_trigger_above_pivot: float
    add2_pct: float
    add2_trigger_above_pivot: float
    max_days_from_entry: int
    max_extension_above_pivot: float
    min_addon_volume_vs_50d_avg: float
    weighted_avg_stop_pct: float


@dataclass(frozen=True, slots=True)
class _Exits:
    hard_stop_pct: float
    trail_activation_gain: float
    trail_buffer: float
    trail_volume_confirm_multiplier: float
    partial_profit_gain: float
    partial_profit_max_days: int
    partial_profit_fraction: float
    climax_min_signals: int
    climax_single_day_gain: float
    climax_single_day_volume_mult: float
    time_stop_weeks: int
    earnings_blackout_exit_days: int
    blacklist_cooldown_days: int


@dataclass(frozen=True, slots=True)
class _Costs:
    """Cost model from canon.

    Slippage is mcap-tiered (large/mid/small) with per-tier min/max
    expressed in basis points. The engine picks tier from PIT mcap and
    applies the tier midpoint per side.
    """

    commission_per_share_usd: float
    large_cap_threshold_usd: float
    small_cap_threshold_usd: float
    large_cap_min_bps: int
    large_cap_max_bps: int
    mid_cap_min_bps: int
    mid_cap_max_bps: int
    small_cap_min_bps: int
    small_cap_max_bps: int


@dataclass(frozen=True, slots=True)
class CanonView:
    """Typed read of canon.yaml. Build via `CanonView.from_dict(load_canon())`."""

    version: str
    c: _CGate
    a: _AGate
    n: _NGate
    s: _SGate
    l_: _LGate
    i: _IGate
    m: _MGate
    universe: _UniverseGate
    sizing: _Sizing
    pyramiding: _Pyramiding
    exits: _Exits
    costs: _Costs

    @classmethod
    def from_dict(cls, canon: dict[str, Any]) -> CanonView:
        """Project the raw canon dict into the typed view.

        Raises KeyError when a required field is missing — we want loud
        failure here because a missing canon field means the YAML drifted
        from the strategy code (or vice versa).
        """
        c = canon["c_gate"]
        a = canon["a_gate"]
        n = canon["n_gate"]
        s = canon["s_gate"]
        ll = canon["l_gate"]
        ii = canon["i_gate"]
        m = canon["m_gate"]
        u = canon["universe"]
        sz = canon["sizing"]
        py = canon["pyramiding"]
        ex = canon["exits"]
        co = canon["costs"]
        slip = co["slippage_bps"]

        return cls(
            version=str(canon["version"]),
            c=_CGate(
                min_eps_yoy_growth=float(c["c1_min_eps_yoy_growth"]),
                require_acceleration=bool(c["c2_require_acceleration"]),
            ),
            a=_AGate(
                min_eps_cagr_3y=float(a["a1_min_eps_cagr_3y"]),
                require_all_positive=bool(a["a1_require_all_positive"]),
                min_ttm_eps_yoy=float(a["a2_min_ttm_eps_yoy"]),
                min_roe=float(a["a3_min_roe"]),
                roe_fallback_to_ratios=bool(a["a3_roe_fallback_to_ratios"]),
                # PR15 additive overrides live at the top level of the merged
                # canon dict (see canslim.config._validate_overrides). When the
                # override file is absent or the key is missing, the defaults
                # below preserve literal canon behaviour.
                max_negative_years_in_5y=int(canon.get("a1_max_negative_years_in_5y", 0)),
                require_recent_high_year=bool(canon.get("a1_require_recent_high_year", False)),
            ),
            n=_NGate(
                lookback_days_52w=int(n["n1_lookback_days_52w"]),
                max_distance_from_high=float(n["n1_max_distance_from_high"]),
                pivot_buffer_pct=float(n["n2_pivot_buffer_pct"]),
            ),
            s=_SGate(
                breakout_volume_multiplier=float(s["s1_breakout_volume_multiplier"]),
            ),
            l_=_LGate(
                rs_universe_threshold=int(ll["l1_rs_universe_threshold"]),
                rs_entry_threshold=int(ll["l1_rs_entry_threshold"]),
                weight_3m=float(ll["l1_weights"]["r_3m"]),
                weight_6m=float(ll["l1_weights"]["r_6m"]),
                weight_9m=float(ll["l1_weights"]["r_9m"]),
                weight_12m=float(ll["l1_weights"]["r_12m"]),
                rs_line_new_high_lookback_days=int(ll["l2_rs_line_new_high_lookback_days"]),
                gics_top_sectors=int(ll["l3_gics_top_sectors"]),
                sector_lookback_days_6m=int(ll["l3_sector_lookback_days_6m"]),
            ),
            i=_IGate(
                ad_window_days=int(ii["i1_ad_window_days"]),
                ad_min_ratio=float(ii["i1_ad_min_ratio"]),
            ),
            m=_MGate(
                spy_sma_period=int(m["m1_spy_sma_period"]),
                exit_buffer=float(m["m1_exit_buffer"]),
                dd_window_days=int(m["m2_dd_window_days"]),
                dd_threshold=int(m["m2_dd_threshold"]),
                dd_min_drop=float(m["m2_dd_min_drop"]),
            ),
            universe=_UniverseGate(
                min_market_cap_usd=float(u["min_market_cap_usd"]),
                min_price_usd=float(u["min_price_usd"]),
                min_avg_daily_dollar_volume_50d_usd=float(u["min_avg_daily_dollar_volume_50d_usd"]),
                min_avg_daily_shares_50d=float(u["min_avg_daily_shares_50d"]),
                min_months_since_ipo=int(u["min_months_since_ipo"]),
            ),
            sizing=_Sizing(
                position_size_pct=float(sz["position_size_pct"]),
                max_open_positions=int(sz["max_open_positions"]),
            ),
            pyramiding=_Pyramiding(
                initial_tranche_pct=float(py["initial_tranche_pct"]),
                add1_pct=float(py["add1_pct"]),
                add1_trigger_above_pivot=float(py["add1_trigger_above_pivot"]),
                add2_pct=float(py["add2_pct"]),
                add2_trigger_above_pivot=float(py["add2_trigger_above_pivot"]),
                max_days_from_entry=int(py["max_days_from_entry"]),
                max_extension_above_pivot=float(py["max_extension_above_pivot"]),
                min_addon_volume_vs_50d_avg=float(py["min_addon_volume_vs_50d_avg"]),
                weighted_avg_stop_pct=float(py["weighted_avg_stop_pct"]),
            ),
            exits=_Exits(
                hard_stop_pct=float(ex["e1_hard_stop_pct"]),
                trail_activation_gain=float(ex["e2_trail_activation_gain"]),
                trail_buffer=float(ex["e2_trail_buffer"]),
                trail_volume_confirm_multiplier=float(ex["e2_trail_volume_confirm_multiplier"]),
                partial_profit_gain=float(ex["e3_partial_profit_gain"]),
                partial_profit_max_days=int(ex["e3_partial_profit_max_days"]),
                partial_profit_fraction=float(ex["e3_partial_profit_fraction"]),
                climax_min_signals=int(ex["e4_climax_min_signals"]),
                climax_single_day_gain=float(ex["e4_climax_single_day_gain"]),
                climax_single_day_volume_mult=float(ex["e4_climax_single_day_volume_mult"]),
                time_stop_weeks=int(ex["e5_time_stop_weeks"]),
                earnings_blackout_exit_days=int(ex["e7_earnings_blackout_exit_days"]),
                blacklist_cooldown_days=int(ex["e8_blacklist_cooldown_days"]),
            ),
            costs=_Costs(
                commission_per_share_usd=float(co["commission_per_share_usd"]),
                large_cap_threshold_usd=float(co["large_cap_threshold_usd"]),
                small_cap_threshold_usd=float(co["small_cap_threshold_usd"]),
                large_cap_min_bps=int(slip["large_cap_min"]),
                large_cap_max_bps=int(slip["large_cap_max"]),
                mid_cap_min_bps=int(slip["mid_cap_min"]),
                mid_cap_max_bps=int(slip["mid_cap_max"]),
                small_cap_min_bps=int(slip["small_cap_min"]),
                small_cap_max_bps=int(slip["small_cap_max"]),
            ),
        )


__all__ = [
    "CanonView",
]
