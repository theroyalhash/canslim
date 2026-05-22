"""Pure Momentum strategy variant (Hypothesis B control, Issue #47).

Andreas Clenow-style "Stocks on the Move" cascade:

    P (prerequisites) -> M (market regime via SPY MA200) -> MOM (mom_12_1 >= p90)

The variant ignores fundamentals entirely; the canon CAN SLIM gates
(C/A/N/S/L/I) are NOT consulted. The point is a control arm against
SEPA (Issue #46) and canon — if Momentum's OOS Calmar matches or
exceeds canon, the bottleneck is the universe / sizing / exit logic,
not the entry-gate cascade.

The cross-sectional p90 threshold is precomputed by
``scripts/precompute_momentum_thresholds.py``; this variant only
reads it. Missing parquet -> hard fail with ``mom.no_threshold``
reason so the operator can grep for the misconfiguration in audit.

PR56 — three-stage optimization (Issue #56):

* **Stage 1 (regime)** — ``_evaluate_m`` extended via
  :func:`~canslim.strategy.variants.momentum_regime.evaluate_m_strict`
  with optional MA50>MA200 / VIX / breadth checks. Default ON.
* **Stage 2 (ATR trail)** — ``MomentumExitParams`` is read by the
  engine and passed into :func:`~canslim.strategy.strategy.plan_exits`
  via the variant-gated ``momentum_exit_params`` kwarg. Default ON.
* **Stage 3 (sector cap)** — ``MomentumSectorParams`` is read by the
  engine and passed into :func:`~canslim.strategy.strategy.plan_entries`
  via the variant-gated ``sector_cap`` kwarg. Default ON with
  ``max_per_sector_group=2``.

All three stages are knob-controlled (set to ``None``/``False`` to
revert to the PR55 baseline). canon / SEPA / breakout52w paths see
``None`` for every PR56 kwarg and are therefore byte-identical.

References:
    * Clenow, A. *Stocks on the Move* (2015), Ch. 7 (12-1 momentum),
      Ch. 8 (regime filter).
    * Faber, M. T. "A Quantitative Approach to Tactical Asset
      Allocation", *Journal of Wealth Management* (2007).
    * Tharp, V. K. *Trade Your Way to Financial Freedom* — ATR
      trailing stop framework.
    * O'Neil, W. J. *How to Make Money in Stocks* — MarketSmith
      sector concentration default (max 2 per industry group).
    * Jegadeesh & Titman, "Returns to Buying Winners and Selling
      Losers", *Journal of Finance* 48 (1993).
"""

from __future__ import annotations

import functools
from datetime import date
from pathlib import Path

from canslim.backtest.momentum_thresholds import load_p90_threshold
from canslim.data.bars import load_bars
from canslim.strategy.canon_view import CanonView
from canslim.strategy.gates import EntryContext, GateResult
from canslim.strategy.market_state import compute_market_state, snapshot_for
from canslim.strategy.variants.momentum_params import (
    MomentumExitParams,
    MomentumParams,
    MomentumSectorParams,
)
from canslim.strategy.variants.momentum_regime import evaluate_m_strict

# SPY proxy lives at the engine-wide ``SPY_SYMBOL`` already, but
# importing the constant would couple this module to ``engine`` and
# pull a wider dependency than needed; the literal is fine here.
_SPY_SYMBOL = "SPY"


class MomentumStrategy:
    """Pluggable variant implementing the P -> M -> MOM cascade."""

    name = "momentum"
    # PR54 — opt-in into the relaxed upstream filters that PR52
    # introduced. The PR52 class comment flagged Momentum as a
    # deferred candidate ("momentum unconstrained universe") with
    # the rationale that its ``evaluate_entry`` consults neither
    # ``ctx.pattern`` (the P / M / MOM cascade is regime + features
    # only) nor ``ctx.rs_table`` (the ranking gate works on
    # ``mom_12_1`` from the features cache, not on the canon IBD
    # RS percentile). This PR completes that deferred work.
    #
    # * ``l_rs_threshold = 70`` matches breakout52w so the upcoming
    #   acceptance run is apples-to-apples. Momentum's own ranking
    #   gate is ``mom_12_1 >= p90`` (a separate, stricter percentile
    #   on a different metric); the canon-scale upstream knob is
    #   effectively a liquidity / quality floor below which we do
    #   not even bother computing momentum.
    # * ``requires_canonical_pattern = False`` reflects the real
    #   design — Momentum's entry signal IS the
    #   regime + ranking cascade, not a cup/handle/VCP shape.
    #
    # Was: 85 / True (PR47 + PR52). PR47 acceptance metrics ran on
    # the bug'nut infra where neither knob mattered; the PR54
    # acceptance run will give Momentum its first honest read.
    l_rs_threshold = 70
    requires_canonical_pattern = False

    def __init__(self, params: MomentumParams | None = None) -> None:
        self.params = params if params is not None else MomentumParams()
        # Instance-level cache of the SPY regime DataFrame. Keyed by
        # the absolute cache_dir string so multiple engines under the
        # same process do not collide.
        self._regime_cache: dict[str, object] = {}

    # ------------------------------------------------------------------
    # Cascade
    # ------------------------------------------------------------------

    def evaluate_entry(
        self,
        ctx: EntryContext,
        canon: CanonView,
    ) -> tuple[bool, list[GateResult]]:
        # `canon` is part of the Protocol surface but the Pure Momentum
        # variant ignores all canon parameters by design; the argument
        # is kept so the dispatch site can pass canon uniformly.
        del canon
        results: list[GateResult] = []
        cache_dir = ctx.cache_dir_for_fundamentals
        if not isinstance(cache_dir, Path):
            cache_dir = Path(str(cache_dir))

        # P-block — hard prerequisites in the order specified in the brief.
        p_pass, p_result = self._evaluate_p(ctx, cache_dir)
        results.append(p_result)
        if not p_pass:
            return False, results

        # M-block — SPY regime filter. PR56 wraps the canon-PR47
        # MA200 check with optional MA50/MA200, VIX, and breadth
        # filters; when ``regime.m_regime_strict=False`` we fall back
        # to the PR47 path verbatim.
        m_pass, m_result = self._evaluate_m(cache_dir, ctx.bar_date)
        results.append(m_result)
        if not m_pass:
            return False, results

        # MOM — final ranking gate via precomputed p90 threshold.
        mom_pass, mom_result = self._evaluate_mom(ctx, cache_dir)
        results.append(mom_result)
        if not mom_pass:
            return False, results

        return True, results

    # ------------------------------------------------------------------
    # P — prerequisites
    # ------------------------------------------------------------------

    def _evaluate_p(
        self,
        ctx: EntryContext,
        cache_dir: Path,
    ) -> tuple[bool, GateResult]:
        """Eligibility prerequisites; failure modes are disjoint reasons."""
        # Local import keeps the module-level surface small and avoids
        # a circular dependency if the feature cache ever grows to
        # import strategy code.
        from canslim.backtest.features_cache import features_as_of

        feat = features_as_of(cache_dir, ctx.symbol, bar_date=ctx.bar_date)
        if feat is None:
            return False, GateResult(name="P", passed=False, reason="p.no_features")

        slope = feat.get("ma200_slope_50d")
        if slope is None or float(slope) <= 0:
            return False, GateResult(
                name="P",
                passed=False,
                reason="p.no_uptrend",
                value=(None if slope is None else float(slope)),
            )

        dv50 = feat.get("dollar_volume_50d")
        if dv50 is None or float(dv50) < self.params.dollar_volume_min:
            return False, GateResult(
                name="P",
                passed=False,
                reason="p.illiquid",
                value=(None if dv50 is None else float(dv50)),
            )

        if ctx.bars_to_date.height < self.params.min_history_bars:
            return False, GateResult(
                name="P",
                passed=False,
                reason="p.history_short",
                value=float(ctx.bars_to_date.height),
            )

        return True, GateResult(name="P", passed=True, reason="p.ok")

    # ------------------------------------------------------------------
    # M — market regime via SPY MA200
    # ------------------------------------------------------------------

    def _evaluate_m(
        self,
        cache_dir: Path,
        bar_date: date,
    ) -> tuple[bool, GateResult]:
        """M-gate. PR56-strict if enabled; PR47-MA200 fallback otherwise."""
        regime = self._regime_frame(cache_dir)
        if regime is None:
            return False, GateResult(name="M", passed=False, reason="m.no_spy_bars")
        snapshot = snapshot_for(regime, bar_date)  # type: ignore[arg-type]
        if snapshot is None:
            return False, GateResult(
                name="M",
                passed=False,
                reason="m.regime_unknown",
            )
        if self.params.regime.m_regime_strict:
            # Stage 1 — delegate to the strict producer in momentum_regime.
            return evaluate_m_strict(
                snapshot=snapshot,
                regime_params=self.params.regime,
                cache_dir=cache_dir,
                bar_date=bar_date,
            )
        # PR47 fallback path — SPY MA200 only.
        if snapshot.spy_sma200 is None:
            return False, GateResult(
                name="M",
                passed=False,
                reason="m.regime_unknown",
            )
        if not snapshot.above_sma200:
            return False, GateResult(
                name="M",
                passed=False,
                reason="m.regime_off",
                value=float(snapshot.spy_close),
            )
        return True, GateResult(
            name="M",
            passed=True,
            reason="m.regime_on",
            value=float(snapshot.spy_close),
        )

    def _regime_frame(self, cache_dir: Path) -> object | None:
        """Lazily compute and cache the SPY regime frame for this engine."""
        key = str(cache_dir.resolve())
        if key in self._regime_cache:
            return self._regime_cache[key]
        spy_bars = load_bars(cache_dir, _SPY_SYMBOL)
        if spy_bars.is_empty():
            self._regime_cache[key] = None
            return None
        # Reuse the canon m-gate computation for SMA200 + DD; we only
        # consume `above_sma200`, but keeping the same producer avoids
        # divergence with the canon path.
        frame = compute_market_state(spy_bars)
        self._regime_cache[key] = frame
        return frame

    # ------------------------------------------------------------------
    # MOM — final momentum gate
    # ------------------------------------------------------------------

    def _evaluate_mom(  # noqa: PLR0911 -- each early return is a distinct failure reason
        self,
        ctx: EntryContext,
        cache_dir: Path,
    ) -> tuple[bool, GateResult]:
        """mom_12_1 >= cross-sectional p90 (or > 0 when threshold disabled)."""
        from canslim.backtest.features_cache import features_as_of

        feat = features_as_of(cache_dir, ctx.symbol, bar_date=ctx.bar_date)
        # P already short-circuited a missing features row, but the
        # belt-and-braces None guard keeps mypy + future call paths happy.
        if feat is None:
            return False, GateResult(name="MOM", passed=False, reason="mom.no_features")
        mom = feat.get("mom_12_1")
        if mom is None:
            return False, GateResult(name="MOM", passed=False, reason="mom.no_score")
        mom_f = float(mom)

        if not self.params.use_p90_threshold:
            # Zero-threshold mode — purely positive 12-1 momentum.
            if mom_f <= 0:
                return False, GateResult(
                    name="MOM",
                    passed=False,
                    reason="mom.non_positive",
                    value=mom_f,
                )
            return True, GateResult(name="MOM", passed=True, reason="mom.pass", value=mom_f)

        threshold = load_p90_threshold(cache_dir, ctx.bar_date)
        if threshold is None:
            return False, GateResult(
                name="MOM",
                passed=False,
                reason="mom.no_threshold",
                value=mom_f,
            )
        if mom_f < threshold:
            return False, GateResult(
                name="MOM",
                passed=False,
                reason="mom.below_p90",
                value=mom_f,
            )
        return True, GateResult(name="MOM", passed=True, reason="mom.pass", value=mom_f)


@functools.lru_cache(maxsize=1)
def default_momentum_strategy() -> MomentumStrategy:
    """Module-level singleton convenience (mirrors CanonStrategy usage)."""
    return MomentumStrategy()


__all__ = [
    "MomentumExitParams",
    "MomentumParams",
    "MomentumSectorParams",
    "MomentumStrategy",
    "default_momentum_strategy",
]
