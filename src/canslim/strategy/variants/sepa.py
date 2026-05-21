"""SEPA strategy variant (Hypothesis A, Issue #46).

Cascade: T (Stage-2 trend template) -> R (RS+earnings composite) ->
Q (quality composite) -> N -> S -> L -> I. The N/S/L/I tail
delegates verbatim to ``canslim.strategy.gates``; the T/R/Q head is
the SEPA-specific substitute for the canon C/A block.

Canon (`evaluate_all`) is NOT modified by this module. Default
``--strategy-variant=canon`` runs remain byte-for-byte identical.

Parameter loading: ``SepaParams.from_yaml(path)`` reads
``config/variants/sepa.yaml``. Missing file -> built-in defaults that
match the YAML defaults verbatim.

References:
  - Minervini, M. *Trade Like a Stock Market Wizard* (2013), Ch. 4.
  - Weinstein, S. *Secrets for Profiting in Bull and Bear Markets*
    (1988), Stage Analysis.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from canslim.backtest.features_cache import features_as_of
from canslim.strategy.canon_view import CanonView
from canslim.strategy.composite_helpers import (
    _load_annual_income,
    _load_key_metrics,
    _load_quarterly_income,
    composite_r_score,
    earnings_consistency_score,
    margin_trend_score,
    quarterly_eps_yoy_pair,
    sales_yoy_score,
)
from canslim.strategy.gates import (
    EntryContext,
    GateResult,
    evaluate_i,
    evaluate_l,
    evaluate_n,
    evaluate_s,
)

# ---------------------------------------------------------------------------
# Parameter dataclasses (one block per Issue #46 section)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TrendTemplateParams:
    """Stage-2 trend template thresholds (Issue #46 section 2.1)."""

    ma50_above_ma200: bool = True
    ma200_slope_50d_min: float = 0.0
    pct_above_52w_low_min: float = 0.25  # close >= (1 + min) * low
    pct_below_52w_high_max: float = 0.25  # close >= (1 - max) * high
    rs_rank_252_min: float = 0.70
    price_floor: float = 20.0
    dollar_volume_50d_min: float = 5_000_000.0


@dataclass(frozen=True, slots=True)
class CompositeRParams:
    """Composite R (RS-Earnings) weights and threshold (section 2.2)."""

    weight_rs: float = 0.5
    weight_eps_yoy: float = 0.3
    weight_eps_accel: float = 0.2
    eps_yoy_normaliser: float = 0.25
    threshold: float = 0.55


@dataclass(frozen=True, slots=True)
class CompositeQParams:
    """Composite Q (quality) weights and threshold (section 2.3)."""

    weight_margin_trend: float = 0.4
    weight_sales_yoy: float = 0.3
    weight_earnings_consistency: float = 0.3
    sales_yoy_normaliser: float = 0.10
    threshold: float = 0.45


@dataclass(frozen=True, slots=True)
class SepaParams:
    """Bundled SEPA variant parameters."""

    trend_template: TrendTemplateParams = field(default_factory=TrendTemplateParams)
    composite_r: CompositeRParams = field(default_factory=CompositeRParams)
    composite_q: CompositeQParams = field(default_factory=CompositeQParams)

    @classmethod
    def from_yaml(cls, path: Path | None) -> SepaParams:
        """Read params from a YAML file. Missing file -> built-in defaults."""
        if path is None or not path.exists():
            return cls()
        import yaml

        raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        tt_raw = raw.get("trend_template") or {}
        cr_raw = raw.get("composite_r") or {}
        cq_raw = raw.get("composite_q") or {}
        return cls(
            trend_template=TrendTemplateParams(
                ma50_above_ma200=bool(tt_raw.get("ma50_above_ma200", True)),
                ma200_slope_50d_min=float(tt_raw.get("ma200_slope_50d_min", 0.0)),
                pct_above_52w_low_min=float(tt_raw.get("pct_above_52w_low_min", 0.25)),
                pct_below_52w_high_max=float(tt_raw.get("pct_below_52w_high_max", 0.25)),
                rs_rank_252_min=float(tt_raw.get("rs_rank_252_min", 0.70)),
                price_floor=float(tt_raw.get("price_floor", 20.0)),
                dollar_volume_50d_min=float(tt_raw.get("dollar_volume_50d_min", 5_000_000.0)),
            ),
            composite_r=CompositeRParams(
                weight_rs=float(cr_raw.get("weight_rs", 0.5)),
                weight_eps_yoy=float(cr_raw.get("weight_eps_yoy", 0.3)),
                weight_eps_accel=float(cr_raw.get("weight_eps_accel", 0.2)),
                eps_yoy_normaliser=float(cr_raw.get("eps_yoy_normaliser", 0.25)),
                threshold=float(cr_raw.get("threshold", 0.55)),
            ),
            composite_q=CompositeQParams(
                weight_margin_trend=float(cq_raw.get("weight_margin_trend", 0.4)),
                weight_sales_yoy=float(cq_raw.get("weight_sales_yoy", 0.3)),
                weight_earnings_consistency=float(cq_raw.get("weight_earnings_consistency", 0.3)),
                sales_yoy_normaliser=float(cq_raw.get("sales_yoy_normaliser", 0.10)),
                threshold=float(cq_raw.get("threshold", 0.45)),
            ),
        )


DEFAULT_SEPA_PARAMS = SepaParams()
_DEFAULT_PARAMS_PATH = Path(__file__).resolve().parents[3] / "config" / "variants" / "sepa.yaml"


# ---------------------------------------------------------------------------
# Trend Template (T)
# ---------------------------------------------------------------------------


def _evaluate_t(  # noqa: PLR0911, PLR0912 -- each early return is a distinct template failure
    ctx: EntryContext,
    params: TrendTemplateParams,
) -> tuple[bool, list[GateResult]]:
    """Stage-2 trend template, eight hard rules (Issue #46 section 2.1).

    The features cache is the primary signal source. ``ctx.bars_to_date``
    fills in T5 / T6 (52w low / high) which the features schema does
    not yet carry directly.
    """
    cache_dir = ctx.cache_dir_for_fundamentals
    if not isinstance(cache_dir, Path):
        cache_dir = Path(str(cache_dir))

    feat = features_as_of(cache_dir, ctx.symbol, bar_date=ctx.bar_date)
    if feat is None:
        return False, [GateResult(name="T", passed=False, reason="t.no_features")]

    # Dollar volume liquidity (bar-relative; lives inside T as the brief
    # explicitly directs, not in the static universe filter).
    dv50 = feat.get("dollar_volume_50d")
    if dv50 is None or float(dv50) < params.dollar_volume_50d_min:
        return False, [
            GateResult(
                name="T",
                passed=False,
                reason="t.dollar_volume_below",
                value=(None if dv50 is None else float(dv50)),
            )
        ]

    # Close lives in ctx.bars_to_date (features cache stores derived
    # rolling metrics, not raw close). Use the last available bar.
    if ctx.bars_to_date.is_empty():
        return False, [GateResult(name="T", passed=False, reason="t.no_bars")]
    last = ctx.bars_to_date.tail(1)
    close = float(last["close"][0])

    ma50 = feat.get("ma50")
    ma200 = feat.get("ma200")
    if ma50 is None or ma200 is None:
        return False, [GateResult(name="T", passed=False, reason="t.no_mas")]

    if close <= float(ma50):
        return False, [GateResult(name="T", passed=False, reason="t.template_1", value=close)]
    if close <= float(ma200):
        return False, [GateResult(name="T", passed=False, reason="t.template_2", value=close)]
    if params.ma50_above_ma200 and float(ma50) <= float(ma200):
        return False, [GateResult(name="T", passed=False, reason="t.template_3", value=float(ma50))]

    slope = feat.get("ma200_slope_50d")
    if slope is None or float(slope) <= params.ma200_slope_50d_min:
        return False, [
            GateResult(
                name="T",
                passed=False,
                reason="t.template_4",
                value=(None if slope is None else float(slope)),
            )
        ]

    # 52-week low / high from ctx.bars_to_date (last 252 bars).
    # polars `.min()` / `.max()` are typed as a wide union, but for a
    # Float64 series the runtime value is always float|None. The empty
    # frame is already short-circuited above (`bars_to_date.is_empty()`).
    window = ctx.bars_to_date.tail(252)
    lo52_raw = window["low"].min()
    hi52_raw = window["high"].max()
    if lo52_raw is None or hi52_raw is None:
        return False, [GateResult(name="T", passed=False, reason="t.no_bars")]
    lo52 = float(lo52_raw)  # type: ignore[arg-type]
    hi52 = float(hi52_raw)  # type: ignore[arg-type]
    if close < (1.0 + params.pct_above_52w_low_min) * lo52:
        return False, [GateResult(name="T", passed=False, reason="t.template_5", value=close)]
    if close < (1.0 - params.pct_below_52w_high_max) * hi52:
        return False, [GateResult(name="T", passed=False, reason="t.template_6", value=close)]

    rs = feat.get("rs_rank_252")
    if rs is None or float(rs) < params.rs_rank_252_min:
        return False, [
            GateResult(
                name="T",
                passed=False,
                reason="t.template_7",
                value=(None if rs is None else float(rs)),
            )
        ]

    if close < params.price_floor:
        return False, [GateResult(name="T", passed=False, reason="t.template_8", value=close)]

    return True, [GateResult(name="T", passed=True, reason="t.ok")]


# ---------------------------------------------------------------------------
# Composite R
# ---------------------------------------------------------------------------


def _evaluate_r(
    ctx: EntryContext,
    params: CompositeRParams,
) -> tuple[bool, GateResult]:
    """Composite R = RS rank + EPS YoY + EPS YoY acceleration."""
    cache_dir = ctx.cache_dir_for_fundamentals
    if not isinstance(cache_dir, Path):
        cache_dir = Path(str(cache_dir))
    feat = features_as_of(cache_dir, ctx.symbol, bar_date=ctx.bar_date)
    rs = None if feat is None else feat.get("rs_rank_252")
    if rs is None:
        return False, GateResult(name="R", passed=False, reason="r.no_rs")

    quarterly = _load_quarterly_income(cache_dir, ctx.symbol)
    yoy_pair = quarterly_eps_yoy_pair(quarterly, as_of=ctx.bar_date)
    eps_yoy, eps_yoy_prior = yoy_pair
    if eps_yoy is None:
        return False, GateResult(name="R", passed=False, reason="r.no_quarterly_eps")

    score = composite_r_score(
        rs_rank_252=float(rs),
        eps_yoy=eps_yoy,
        eps_yoy_prior=eps_yoy_prior,
        weight_rs=params.weight_rs,
        weight_eps_yoy=params.weight_eps_yoy,
        weight_eps_accel=params.weight_eps_accel,
        eps_yoy_normaliser=params.eps_yoy_normaliser,
    )
    if score < params.threshold:
        return False, GateResult(name="R", passed=False, reason="r.composite_below", value=score)
    return True, GateResult(name="R", passed=True, reason="r.ok", value=score)


# ---------------------------------------------------------------------------
# Composite Q
# ---------------------------------------------------------------------------


def _evaluate_q(
    ctx: EntryContext,
    params: CompositeQParams,
) -> tuple[bool, GateResult]:
    """Composite Q = margin trend + sales YoY + earnings consistency."""
    cache_dir = ctx.cache_dir_for_fundamentals
    if not isinstance(cache_dir, Path):
        cache_dir = Path(str(cache_dir))

    quarterly = _load_quarterly_income(cache_dir, ctx.symbol)
    annual = _load_annual_income(cache_dir, ctx.symbol)
    metrics = _load_key_metrics(cache_dir, ctx.symbol)

    if not quarterly:
        return False, GateResult(name="Q", passed=False, reason="q.no_quarterly_income")

    margin = margin_trend_score(metrics, as_of=ctx.bar_date)
    sales = sales_yoy_score(annual, as_of=ctx.bar_date, normaliser=params.sales_yoy_normaliser)
    if sales is None:
        return False, GateResult(name="Q", passed=False, reason="q.no_sales_data")

    consistency, _n_pos, _n_data = earnings_consistency_score(quarterly, as_of=ctx.bar_date)
    score = (
        params.weight_margin_trend * margin
        + params.weight_sales_yoy * sales
        + params.weight_earnings_consistency * consistency
    )
    if score < params.threshold:
        return False, GateResult(name="Q", passed=False, reason="q.composite_below", value=score)
    return True, GateResult(name="Q", passed=True, reason="q.ok", value=score)


# ---------------------------------------------------------------------------
# Variant entry point
# ---------------------------------------------------------------------------


class SepaStrategy:
    """Hypothesis A: SEPA-style entry cascade.

    Reuses canon N / S / L / I gates verbatim; replaces C / A with the
    T / R / Q composite. Pure delegate at the tail keeps invariance
    obvious: anything not under T / R / Q behaves like canon by
    construction.
    """

    name = "sepa"
    # PR52 — SEPA delegates the N gate to ``evaluate_n`` which requires
    # a canonical PatternMatch, and its L tail uses the canon L-gate
    # (rs >= 85). Keep both upstream pre-filters at canon defaults so
    # behaviour is unchanged vs PR46/PR48.
    l_rs_threshold = 85
    requires_canonical_pattern = True

    def __init__(self, params: SepaParams | None = None) -> None:
        if params is None:
            params = SepaParams.from_yaml(_DEFAULT_PARAMS_PATH)
        self.params = params

    def evaluate_entry(
        self,
        ctx: EntryContext,
        canon: CanonView,
    ) -> tuple[bool, list[GateResult]]:
        results: list[GateResult] = []

        t_pass, t_results = _evaluate_t(ctx, self.params.trend_template)
        results.extend(t_results)
        if not t_pass:
            return False, results

        r_pass, r_result = _evaluate_r(ctx, self.params.composite_r)
        results.append(r_result)
        if not r_pass:
            return False, results

        q_pass, q_result = _evaluate_q(ctx, self.params.composite_q)
        results.append(q_result)
        if not q_pass:
            return False, results

        for evaluator in (evaluate_n, evaluate_s, evaluate_l, evaluate_i):
            result = evaluator(ctx, canon)
            results.append(result)
            if not result.passed:
                return False, results

        return True, results


__all__ = [
    "DEFAULT_SEPA_PARAMS",
    "CompositeQParams",
    "CompositeRParams",
    "SepaParams",
    "SepaStrategy",
    "TrendTemplateParams",
]
