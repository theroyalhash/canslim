"""breakout52w strategy variant (Issue #50, PR50).

Slim variant on top of canon infrastructure: a 52-week high breakout
with volume confirmation (the B gate), layered with a relaxed CANSLIM
screen — RS rank lowered, MA200 slope requirement dropped, but market
regime (SPY > MA200) and trend (MA50 > MA200) kept ON. The S and I
canon gates are still consulted (institutional sponsorship and supply
filters are non-relaxed); C and A delegate to canon as well.

Cascade (B → L_relaxed → C → A → S → I):

    B  — 52w high breakout + price floor + volume confirm + trend.
    L_r — RS percentile >= ``rs_entry_threshold_relaxed`` (canon-scale 0..99).
    C  — canon evaluate_c (current quarterly EPS).
    A  — canon evaluate_a (annual EPS trend).
    S  — canon evaluate_s (Supply/float).
    I  — canon evaluate_i (institutional A/D).

The N (new high / breakout) canon gate is REPLACED by B in the
breakout52w cascade — both gates encode "stock is breaking out", but B
uses a wider 52-week reference window and a tolerance band, while
canon N requires a tight cup/handle pivot. The M (market regime) gate
is enforced at the portfolio level in ``engine._step`` — the variant
itself does not re-check SPY here, the engine short-circuits the bar
when ``regime_open_now`` is False.

Variant-gated exits (BE-after-1R) live in ``strategy.plan_exits`` and
are activated via ``BreakoutParams.enable_breakeven_after_1r``; the
engine wires that flag through.

References:
    * William J. O'Neil, *How to Make Money in Stocks* (4th ed.) —
      breakout entry, 7% stop.
    * Mark Minervini, *Trade Like a Stock Market Wizard*, Ch. 10
      "How to Use Stops" — breakeven stop after first measured move.
    * Van K. Tharp, *Trade Your Way to Financial Freedom* —
      R-multiple framework.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from canslim.backtest.features_cache import features_as_of
from canslim.strategy.canon_view import CanonView
from canslim.strategy.gates import (
    EntryContext,
    GateResult,
    evaluate_a,
    evaluate_c,
    evaluate_i,
    evaluate_s,
)

_DEFAULT_PARAMS_PATH = (
    Path(__file__).resolve().parents[3] / "config" / "variants" / "breakout52w.yaml"
)


@dataclass(frozen=True, slots=True)
class BreakoutEntryParams:
    """Entry-side knobs for the B (breakout) gate + relaxed screen."""

    breakout_lookback_days: int = 252
    breakout_tolerance_pct: float = 0.02
    breakout_volume_multiplier: float = 1.40
    rs_rank_252_min: float = 0.70
    rs_entry_threshold_relaxed: int = 70
    price_min_usd: float = 15.0
    require_ma50_above_ma200: bool = True
    require_ma200_slope_positive: bool = False
    require_spy_above_ma200: bool = True


@dataclass(frozen=True, slots=True)
class BreakoutExitParams:
    """Exit-side knobs (variant-gated; canon path is untouched)."""

    enable_breakeven_after_1r: bool = True


@dataclass(frozen=True, slots=True)
class BreakoutParams:
    """All breakout52w parameters in one struct."""

    entry: BreakoutEntryParams = field(default_factory=BreakoutEntryParams)
    exit_: BreakoutExitParams = field(default_factory=BreakoutExitParams)

    @classmethod
    def from_yaml(cls, path: Path | None = None) -> BreakoutParams:
        """Load params from a YAML file; missing file -> defaults verbatim."""
        target = path if path is not None else _DEFAULT_PARAMS_PATH
        if not target.is_file():
            return cls()
        with target.open(encoding="utf-8") as fh:
            raw: dict[str, Any] = yaml.safe_load(fh) or {}
        entry_raw = raw.get("entry") or {}
        exit_raw = raw.get("exit") or {}
        defaults_entry = BreakoutEntryParams()
        defaults_exit = BreakoutExitParams()
        entry = BreakoutEntryParams(
            breakout_lookback_days=int(
                entry_raw.get("breakout_lookback_days", defaults_entry.breakout_lookback_days)
            ),
            breakout_tolerance_pct=float(
                entry_raw.get("breakout_tolerance_pct", defaults_entry.breakout_tolerance_pct)
            ),
            breakout_volume_multiplier=float(
                entry_raw.get(
                    "breakout_volume_multiplier", defaults_entry.breakout_volume_multiplier
                )
            ),
            rs_rank_252_min=float(entry_raw.get("rs_rank_252_min", defaults_entry.rs_rank_252_min)),
            rs_entry_threshold_relaxed=int(
                entry_raw.get(
                    "rs_entry_threshold_relaxed", defaults_entry.rs_entry_threshold_relaxed
                )
            ),
            price_min_usd=float(entry_raw.get("price_min_usd", defaults_entry.price_min_usd)),
            require_ma50_above_ma200=bool(
                entry_raw.get("require_ma50_above_ma200", defaults_entry.require_ma50_above_ma200)
            ),
            require_ma200_slope_positive=bool(
                entry_raw.get(
                    "require_ma200_slope_positive",
                    defaults_entry.require_ma200_slope_positive,
                )
            ),
            require_spy_above_ma200=bool(
                entry_raw.get("require_spy_above_ma200", defaults_entry.require_spy_above_ma200)
            ),
        )
        exit_ = BreakoutExitParams(
            enable_breakeven_after_1r=bool(
                exit_raw.get("enable_breakeven_after_1r", defaults_exit.enable_breakeven_after_1r)
            ),
        )
        return cls(entry=entry, exit_=exit_)


DEFAULT_BREAKOUT_PARAMS = BreakoutParams()


# ---------------------------------------------------------------------------
# B-gate — 52w high breakout + relaxed screen
# ---------------------------------------------------------------------------


def _evaluate_b(  # noqa: PLR0911, PLR0912 -- each early return is a distinct failure mode
    ctx: EntryContext,
    params: BreakoutEntryParams,
) -> GateResult:
    """52-week high breakout + relaxed-screen check.

    The check is intentionally pure / self-contained: features come
    from the precomputed cache at ``ctx.cache_dir_for_fundamentals``,
    OHLCV from ``ctx.bars_to_date``. No fundamentals access.
    """
    cache_dir = ctx.cache_dir_for_fundamentals
    if not isinstance(cache_dir, Path):
        cache_dir = Path(str(cache_dir))
    feat = features_as_of(cache_dir, ctx.symbol, bar_date=ctx.bar_date)
    if feat is None:
        return GateResult(name="B", passed=False, reason="b.no_features")

    bars = ctx.bars_to_date
    lookback = params.breakout_lookback_days
    if bars.height < lookback:
        return GateResult(name="B", passed=False, reason="b.insufficient_history")

    window = bars.tail(lookback)
    close_raw = window["close"].tail(1).item()
    if close_raw is None:
        return GateResult(name="B", passed=False, reason="b.no_close")
    close = float(close_raw)

    # 52-week high from the same window. We use the closing-price high
    # (not intra-day high) so the breakout test matches the canon
    # close-based pivot semantics.
    high_52w_raw = window["close"].max()
    if high_52w_raw is None:
        return GateResult(name="B", passed=False, reason="b.no_high")
    high_52w = float(high_52w_raw)  # type: ignore[arg-type]
    breakout_threshold = high_52w * (1.0 - params.breakout_tolerance_pct)
    if close < breakout_threshold:
        return GateResult(
            name="B",
            passed=False,
            reason="b.below_pivot",
            value=close,
        )

    # Volume confirmation: today's volume vs trailing 50-day average.
    vol_today_raw = window["volume"].tail(1).item()
    if vol_today_raw is None:
        return GateResult(name="B", passed=False, reason="b.no_volume")
    vol_today = float(vol_today_raw)
    adv_50 = window["volume"].tail(50)
    if adv_50.is_empty():
        return GateResult(name="B", passed=False, reason="b.no_adv50")
    adv_50_mean_raw = adv_50.mean()
    if adv_50_mean_raw is None:
        return GateResult(name="B", passed=False, reason="b.no_adv50")
    adv_50_mean = float(adv_50_mean_raw)  # type: ignore[arg-type]
    if adv_50_mean <= 0:
        return GateResult(name="B", passed=False, reason="b.no_adv50")
    vol_mult = vol_today / adv_50_mean
    if vol_mult < params.breakout_volume_multiplier:
        return GateResult(
            name="B",
            passed=False,
            reason="b.low_volume_mult",
            value=vol_mult,
        )

    # Relaxed screen — price floor.
    if close < params.price_min_usd:
        return GateResult(
            name="B",
            passed=False,
            reason="b.below_price_floor",
            value=close,
        )

    # Relaxed screen — uptrend filter via MA50 > MA200.
    if params.require_ma50_above_ma200:
        ma50 = feat.get("ma50")
        ma200 = feat.get("ma200")
        if ma50 is None or ma200 is None:
            return GateResult(name="B", passed=False, reason="b.no_ma")
        if float(ma50) <= float(ma200):
            return GateResult(
                name="B",
                passed=False,
                reason="b.no_uptrend",
                value=float(ma50),
            )

    # Relaxed screen — optional MA200 slope (canon requires > 0, default OFF here).
    if params.require_ma200_slope_positive:
        slope = feat.get("ma200_slope_50d")
        if slope is None or float(slope) <= 0:
            return GateResult(
                name="B",
                passed=False,
                reason="b.slope_non_positive",
                value=(None if slope is None else float(slope)),
            )

    # Relaxed screen — RS percentile (features-cache scale, 0..1).
    rs_rank = feat.get("rs_rank_252")
    if rs_rank is None:
        return GateResult(name="B", passed=False, reason="b.no_rs_rank")
    rs_rank_f = float(rs_rank)
    if rs_rank_f < params.rs_rank_252_min:
        return GateResult(
            name="B",
            passed=False,
            reason="b.rs_rank_below",
            value=rs_rank_f,
        )

    return GateResult(name="B", passed=True, reason="b.pass", value=close)


def _evaluate_l_relaxed(ctx: EntryContext, threshold: int) -> GateResult:
    """L-gate with a relaxed RS-percentile threshold (canon-style 0..99 scale).

    Sector top-rank bonus is NOT enforced for the relaxed variant —
    the brief explicitly removes the canon l3 sector filter to widen
    the candidate set.
    """
    rs = ctx.rs_table.rating(ctx.symbol)
    if rs is None:
        return GateResult(name="L", passed=False, reason="l1.no_rs")
    if rs < threshold:
        return GateResult(
            name="L",
            passed=False,
            reason=f"l1.rs={rs}<{threshold}",
            value=float(rs),
        )
    return GateResult(name="L", passed=True, reason="l.pass", value=float(rs))


class Breakout52wStrategy:
    """52-week breakout variant — Hypothesis C (FINAL Phase-4 variant)."""

    name = "breakout52w"
    # PR52 — BUG-FIX. Pre-PR52 these two upstream pre-filters were
    # hardcoded at canon defaults (rs >= 85, canonical pattern) in
    # ``engine_scan.scan_candidates``. That meant the variant's own
    # L_relaxed=70 and 52-week breakout signal could only fire on
    # symbols that had ALREADY passed canon RS>=85 AND canon pattern
    # detection — making the relaxation effectively dead code
    # (acceptance: 13 IS / 3 OOS trades). Lowering ``l_rs_threshold``
    # to 70 and dropping the canonical-pattern pre-filter lets the
    # variant's own ``_evaluate_b`` actually see candidates.
    l_rs_threshold = 70
    requires_canonical_pattern = False

    def __init__(self, params: BreakoutParams | None = None) -> None:
        self.params = params if params is not None else BreakoutParams.from_yaml()

    def evaluate_entry(  # noqa: PLR0911 -- one early return per cascade-step failure
        self,
        ctx: EntryContext,
        canon: CanonView,
    ) -> tuple[bool, list[GateResult]]:
        results: list[GateResult] = []

        b_result = _evaluate_b(ctx, self.params.entry)
        results.append(b_result)
        if not b_result.passed:
            return False, results

        l_result = _evaluate_l_relaxed(ctx, self.params.entry.rs_entry_threshold_relaxed)
        results.append(l_result)
        if not l_result.passed:
            return False, results

        # Canon C/A/S/I — these are not relaxed. The brief explicitly
        # keeps fundamentals filters ON; only the RS / breakout / slope
        # screen is loosened.
        c_result = evaluate_c(ctx, canon)
        results.append(c_result)
        if not c_result.passed:
            return False, results

        a_result = evaluate_a(ctx, canon)
        results.append(a_result)
        if not a_result.passed:
            return False, results

        s_result = evaluate_s(ctx, canon)
        results.append(s_result)
        if not s_result.passed:
            return False, results

        i_result = evaluate_i(ctx, canon)
        results.append(i_result)
        if not i_result.passed:
            return False, results

        return True, results


__all__ = [
    "DEFAULT_BREAKOUT_PARAMS",
    "Breakout52wStrategy",
    "BreakoutEntryParams",
    "BreakoutExitParams",
    "BreakoutParams",
]
