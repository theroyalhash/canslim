"""Tests for the SEPA strategy variant (Issue #46, PR46).

Mirrors the brief's section §4 case-list 1-for-1: 28 explicit cases
covering registry wiring, the T trend-template rules, the composite R
and Q scores, integration cascade, YAML loader, and CLI / scan_counters
plumbing.

Most cases drive the variant via direct calls to ``_evaluate_t`` /
``_evaluate_r`` / ``_evaluate_q`` to keep the assertions tight; a
handful of integration tests exercise ``SepaStrategy.evaluate_entry``
end-to-end. The fundamentals + features caches are minted into the
``tmp_path`` per-test.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from canslim.backtest.features_cache import (  # noqa: E402
    FEATURE_COLUMNS,
    FEATURES_DIRNAME,
)
from canslim.backtest.scan_counters import (  # noqa: E402
    GATE_LETTERS,
    SEPA_LETTERS,
    ScanCounters,
)
from canslim.config import load_canon  # noqa: E402
from canslim.data.fundamentals import FundamentalsSnapshot  # noqa: E402
from canslim.data.fundamentals_cache import (  # noqa: E402
    INCOME_COLUMNS,
    KEY_METRICS_COLUMNS,
    FundamentalsEndpoint,
    clear_load_cache,
    parquet_path,
)
from canslim.strategy.canon_view import CanonView  # noqa: E402
from canslim.strategy.composite_helpers import (  # noqa: E402
    composite_r_score,
    earnings_consistency_score,
    margin_trend_score,
    quarterly_eps_yoy_pair,
    sales_yoy_score,
)
from canslim.strategy.gates import EntryContext, GateResult  # noqa: E402
from canslim.strategy.patterns import PatternMatch  # noqa: E402
from canslim.strategy.rs_rating import RSTable  # noqa: E402
from canslim.strategy.variants import (  # noqa: E402
    SepaStrategy,
    get_variant,
    list_variants,
)
from canslim.strategy.variants.sepa import (  # noqa: E402
    DEFAULT_SEPA_PARAMS,
    SepaParams,
    _evaluate_q,
    _evaluate_r,
    _evaluate_t,
)

# ---------------------------------------------------------------------------
# Shared fixtures / helpers
# ---------------------------------------------------------------------------


def _bar_row(*, bar_date: date, close: float, low: float, high: float) -> dict[str, object]:
    return {
        "bar_date": bar_date,
        "open": close,
        "high": high,
        "low": low,
        "close": close,
        "volume": 1_000_000,
        "trade_count": 5_000,
        "vwap": close,
        "dollar_volume": close * 1_000_000,
        "dollar_volume_50d": 1e9,
        "avg_shares_50d": 1e7,
    }


def _bars_252(*, end: date, close: float, low: float, high: float) -> pl.DataFrame:
    rows: list[dict[str, object]] = []
    for i in range(252):
        rows.append(
            _bar_row(
                bar_date=end - timedelta(days=251 - i),
                close=close,
                low=low,
                high=high,
            )
        )
    # Tail row is the bar under test.
    rows[-1] = _bar_row(bar_date=end, close=close, low=low, high=high)
    return pl.DataFrame(rows)


def _write_features(
    cache_dir: Path,
    symbol: str,
    bar_date: date,
    *,
    ma50: float = 90.0,
    ma200: float = 80.0,
    ma200_slope_50d: float = 0.5,
    rs_rank_252: float = 0.85,
    dollar_volume_50d: float = 10_000_000.0,
    atr_14: float = 1.0,
    mom_12_1: float = 0.3,
    dollar_volume_200d: float = 10_000_000.0,
) -> None:
    """Write a single-row features parquet at the canonical path."""
    out = cache_dir / FEATURES_DIRNAME / f"{symbol.upper()}.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    row: dict[str, object] = {
        "bar_date": bar_date,
        "ma50": ma50,
        "ma200": ma200,
        "ma200_slope_50d": ma200_slope_50d,
        "atr_14": atr_14,
        "mom_12_1": mom_12_1,
        "dollar_volume_50d": dollar_volume_50d,
        "dollar_volume_200d": dollar_volume_200d,
        "rs_rank_252": rs_rank_252,
    }
    # Ensure every documented column is present (guards against future
    # schema additions that the variant must continue to read tolerantly).
    for col in FEATURE_COLUMNS:
        row.setdefault(col, None)
    pl.DataFrame([row]).write_parquet(out)


def _income_quarter_rows(
    symbol: str,
    *,
    series: list[tuple[date, datetime, float, float | None]],
) -> list[dict[str, object]]:
    """Build INCOME_QUARTER parquet rows from (period_end, accepted, eps, ni).

    The accepted-date is timezone-aware UTC; that matches the schema.
    """
    out: list[dict[str, object]] = []
    for period_end, accepted, eps, net_income in series:
        out.append(
            {
                "symbol": symbol,
                "period_end": period_end,
                "period_type": "Q",
                "accepted_date": accepted,
                "pit_estimated": False,
                "source_endpoint": "income_quarter",
                "fetched_at": accepted,
                "period_label": f"Q{((period_end.month - 1) // 3) + 1}",
                "calendar_year": period_end.year,
                "fiscal_year": period_end.year,
                "eps": eps,
                "eps_diluted": eps,
                "revenue": 1_000_000.0,
                "net_income": net_income,
            }
        )
    return out


def _write_income_quarter(
    cache_dir: Path,
    symbol: str,
    rows: list[dict[str, object]],
) -> None:
    path = parquet_path(cache_dir, FundamentalsEndpoint.INCOME_QUARTER, symbol)
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema=INCOME_COLUMNS).write_parquet(path)


def _write_income_annual(
    cache_dir: Path,
    symbol: str,
    *,
    series: list[tuple[date, datetime, float]],
) -> None:
    """Annual income rows; `series` is (period_end, accepted_date, revenue)."""
    rows: list[dict[str, object]] = []
    for period_end, accepted, revenue in series:
        rows.append(
            {
                "symbol": symbol,
                "period_end": period_end,
                "period_type": "A",
                "accepted_date": accepted,
                "pit_estimated": False,
                "source_endpoint": "income_annual",
                "fetched_at": accepted,
                "period_label": "FY",
                "calendar_year": period_end.year,
                "fiscal_year": period_end.year,
                "eps": 1.0,
                "eps_diluted": 1.0,
                "revenue": revenue,
                "net_income": revenue * 0.1,
            }
        )
    path = parquet_path(cache_dir, FundamentalsEndpoint.INCOME_ANNUAL, symbol)
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema=INCOME_COLUMNS).write_parquet(path)


def _write_key_metrics(
    cache_dir: Path,
    symbol: str,
    *,
    series: list[tuple[date, datetime, float]],
) -> None:
    """Key-metrics annual rows; `series` is (period_end, accepted, gross_margin)."""
    rows: list[dict[str, object]] = []
    for period_end, accepted, gross_margin in series:
        rows.append(
            {
                "symbol": symbol,
                "period_end": period_end,
                "period_type": "A",
                "accepted_date": accepted,
                "pit_estimated": False,
                "source_endpoint": "key_metrics_annual",
                "fetched_at": accepted,
                "period_label": "FY",
                "roe": 0.20,
                "debt_to_equity": 0.5,
                "current_ratio": 2.0,
                "gross_profit_margin": gross_margin,
                "operating_profit_margin": gross_margin * 0.5,
                "net_profit_margin": gross_margin * 0.3,
                "return_on_assets": 0.10,
            }
        )
    path = parquet_path(cache_dir, FundamentalsEndpoint.KEY_METRICS_ANNUAL, symbol)
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema=KEY_METRICS_COLUMNS).write_parquet(path)


def _quarterly_growth_series(
    *,
    as_of: date,
    accepted_lag_days: int = 30,
    base_eps: float = 1.0,
    growth: float = 1.0,  # 100% YoY by default
    accel: float = 0.2,
    n_quarters: int = 8,
) -> list[tuple[date, datetime, float, float | None]]:
    """Build a series of (period_end, accepted, eps, net_income) tuples.

    The most recent quarter has accepted_date = (as_of - 5 days) so it
    is comfortably eligible. EPS grows quarter over quarter so the YoY
    pair returns (~growth, ~growth-accel).
    """
    series: list[tuple[date, datetime, float, float | None]] = []
    # Generate periods backwards from `as_of - 5d`.
    latest_period_end = date(as_of.year, ((as_of.month - 1) // 3) * 3 + 1, 1) - timedelta(days=1)
    if latest_period_end >= as_of:
        latest_period_end = latest_period_end.replace(year=latest_period_end.year - 1)
    for i in range(n_quarters):
        period_end = latest_period_end - timedelta(days=90 * i)
        # EPS series: latest = base*(1+growth), four-quarters-back = base.
        # Index i=0 = newest. Multiplier rises with each i back.
        # Slot 0  : latest_yoy = growth
        # Slot 1  : prior_yoy  = growth - accel
        if i == 0:
            eps = base_eps * (1 + growth)
        elif i == 1:
            eps = base_eps * (1 + growth - accel)
        elif i in (4, 5):
            eps = base_eps  # four-quarters-back baselines
        else:
            eps = base_eps * (1 + 0.5)
        accepted = datetime.combine(
            period_end + timedelta(days=accepted_lag_days),
            datetime.min.time(),
            tzinfo=UTC,
        )
        series.append((period_end, accepted, eps, eps * 1e6))
    return series


@pytest.fixture(autouse=True)
def _reset_fundamentals_cache() -> Iterator[None]:
    """Ensure module-level load() memoization does not leak between tests."""
    clear_load_cache()
    yield
    clear_load_cache()


@pytest.fixture
def canon() -> CanonView:
    return CanonView.from_dict(load_canon())


def _ctx(
    *,
    cache_dir: Path,
    symbol: str = "AAA",
    bar_date: date,
    close: float = 100.0,
    low: float = 50.0,
    high: float = 110.0,
) -> EntryContext:
    """Build a minimal EntryContext for variant-direct evaluation."""
    bars = _bars_252(end=bar_date, close=close, low=low, high=high)
    snap = FundamentalsSnapshot(
        symbol=symbol,
        bar_date=bar_date,
        eps_q=None,
        eps_diluted_q=None,
        revenue_q=None,
        net_income_q=None,
        period_end_q=None,
        eps_q_pit_estimated=False,
        eps_a=None,
        revenue_a=None,
        period_end_a=None,
        eps_a_pit_estimated=False,
        roe=None,
        debt_to_equity_km=None,
        return_on_assets_km=None,
        period_end_km=None,
        km_pit_estimated=False,
        debt_to_equity_r=None,
        current_ratio_r=None,
        gross_profit_margin_r=None,
        operating_profit_margin_r=None,
        net_profit_margin_r=None,
        period_end_r=None,
        ratios_pit_estimated=False,
    )
    return EntryContext(
        symbol=symbol,
        bar_date=bar_date,
        bars_to_date=bars,
        fundamentals=snap,
        rs_table=RSTable(bar_date=bar_date, rs_by_symbol={symbol: 99}),
        ad_snapshot=None,
        pattern=PatternMatch(
            pattern="cup_with_handle",
            bar_date=bar_date,
            pivot=100.0,
            depth=0.20,
            left_lip=100.0,
            bottom=80.0,
            right_wall=100.0,
            length_bars=30,
        ),
        sector_top_ranked=None,
        cache_dir_for_fundamentals=cache_dir,
    )


# ===========================================================================
# Registry / wiring (cases 1-3)
# ===========================================================================


def test_sepa_is_registered() -> None:
    """Case 1 — `sepa` shows up in list_variants() in deterministic order."""
    variants = list_variants()
    assert "sepa" in variants
    assert variants == sorted(variants)


def test_get_variant_sepa_returns_sepa_strategy() -> None:
    """Case 2 — get_variant('sepa') returns a real SepaStrategy instance."""
    v = get_variant("sepa")
    assert isinstance(v, SepaStrategy)
    assert v.name == "sepa"


def test_sepa_letters_disjoint_from_canon_letters() -> None:
    """Case 3 — T/R/Q must not collide with canon C/A/N/S/L/I."""
    assert set(SEPA_LETTERS).isdisjoint(set(GATE_LETTERS))


# ===========================================================================
# Trend Template T — eight hard rules + dollar-volume + missing inputs
# (cases 4-13)
# ===========================================================================


BAR_DATE = date(2024, 6, 28)


def test_t_missing_features_returns_no_features(tmp_path: Path) -> None:
    """Case 4 — no precomputed features at all -> `t.no_features`."""
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE)
    passed, results = _evaluate_t(ctx, DEFAULT_SEPA_PARAMS.trend_template)
    assert passed is False
    assert results[0].reason == "t.no_features"


def test_t_dollar_volume_below_threshold_fails(tmp_path: Path) -> None:
    """Case 5 — dv50 < 5M kills the candidate with `t.dollar_volume_below`."""
    _write_features(tmp_path, "AAA", BAR_DATE, dollar_volume_50d=1_000_000.0)
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE)
    passed, results = _evaluate_t(ctx, DEFAULT_SEPA_PARAMS.trend_template)
    assert passed is False
    assert results[0].reason == "t.dollar_volume_below"


def test_t_template_1_close_below_ma50(tmp_path: Path) -> None:
    """Case 6 — close <= MA50 fails `t.template_1`."""
    _write_features(tmp_path, "AAA", BAR_DATE, ma50=150.0, ma200=80.0)
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE, close=100.0)
    passed, results = _evaluate_t(ctx, DEFAULT_SEPA_PARAMS.trend_template)
    assert passed is False
    assert results[0].reason == "t.template_1"


def test_t_template_2_close_below_ma200(tmp_path: Path) -> None:
    """Case 7 — close <= MA200 fails `t.template_2`."""
    _write_features(tmp_path, "AAA", BAR_DATE, ma50=90.0, ma200=150.0)
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE, close=100.0)
    passed, results = _evaluate_t(ctx, DEFAULT_SEPA_PARAMS.trend_template)
    assert passed is False
    assert results[0].reason == "t.template_2"


def test_t_template_3_ma50_below_ma200(tmp_path: Path) -> None:
    """Case 8 — MA50 <= MA200 fails `t.template_3`."""
    _write_features(tmp_path, "AAA", BAR_DATE, ma50=70.0, ma200=80.0)
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE, close=100.0)
    passed, results = _evaluate_t(ctx, DEFAULT_SEPA_PARAMS.trend_template)
    assert passed is False
    assert results[0].reason == "t.template_3"


def test_t_template_4_slope_non_positive(tmp_path: Path) -> None:
    """Case 9 — MA200 slope <= 0 fails `t.template_4`."""
    _write_features(tmp_path, "AAA", BAR_DATE, ma200_slope_50d=-0.1)
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE, close=100.0)
    passed, results = _evaluate_t(ctx, DEFAULT_SEPA_PARAMS.trend_template)
    assert passed is False
    assert results[0].reason == "t.template_4"


def test_t_template_5_close_too_close_to_52w_low(tmp_path: Path) -> None:
    """Case 10 — close < 1.25 * 52w low fails `t.template_5`."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    # 52w low = 90 -> 1.25 * 90 = 112.5. close = 100 fails.
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE, close=100.0, low=90.0, high=110.0)
    passed, results = _evaluate_t(ctx, DEFAULT_SEPA_PARAMS.trend_template)
    assert passed is False
    assert results[0].reason == "t.template_5"


def test_t_template_7_rs_rank_below_threshold(tmp_path: Path) -> None:
    """Case 11 — rs_rank_252 < 0.70 fails `t.template_7`."""
    _write_features(tmp_path, "AAA", BAR_DATE, rs_rank_252=0.50)
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE, close=100.0, low=50.0, high=110.0)
    passed, results = _evaluate_t(ctx, DEFAULT_SEPA_PARAMS.trend_template)
    assert passed is False
    assert results[0].reason == "t.template_7"


def test_t_template_8_price_below_floor(tmp_path: Path) -> None:
    """Case 12 — close < $20 fails `t.template_8`."""
    _write_features(tmp_path, "AAA", BAR_DATE, ma50=15.0, ma200=10.0)
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE, close=18.0, low=9.0, high=19.0)
    passed, results = _evaluate_t(ctx, DEFAULT_SEPA_PARAMS.trend_template)
    assert passed is False
    assert results[0].reason == "t.template_8"


def test_t_all_eight_rules_passing(tmp_path: Path) -> None:
    """Case 13 — every rule satisfied -> single ok GateResult."""
    _write_features(
        tmp_path,
        "AAA",
        BAR_DATE,
        ma50=95.0,
        ma200=80.0,
        ma200_slope_50d=0.5,
        rs_rank_252=0.85,
        dollar_volume_50d=10_000_000.0,
    )
    # close=120, low=50 -> 1.25*50=62.5, high=125 -> 0.75*125=93.75
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE, close=120.0, low=50.0, high=125.0)
    passed, results = _evaluate_t(ctx, DEFAULT_SEPA_PARAMS.trend_template)
    assert passed is True
    assert results[0].name == "T"
    assert results[0].passed is True
    assert results[0].reason == "t.ok"


# ===========================================================================
# Composite R (cases 14-18)
# ===========================================================================


def test_r_no_rs_returns_no_rs(tmp_path: Path) -> None:
    """Case 14 — missing rs_rank_252 in features -> `r.no_rs`."""
    _write_features(tmp_path, "AAA", BAR_DATE, rs_rank_252=None)  # type: ignore[arg-type]
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE)
    passed, result = _evaluate_r(ctx, DEFAULT_SEPA_PARAMS.composite_r)
    assert passed is False
    assert result.reason == "r.no_rs"


def test_r_no_quarterly_eps_returns_dedicated_reason(tmp_path: Path) -> None:
    """Case 15 — features present but no income_quarter parquet -> `r.no_quarterly_eps`."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE)
    passed, result = _evaluate_r(ctx, DEFAULT_SEPA_PARAMS.composite_r)
    assert passed is False
    assert result.reason == "r.no_quarterly_eps"


def test_r_below_threshold_fires_composite_below(tmp_path: Path) -> None:
    """Case 16 — composite score < 0.55 fails `r.composite_below`."""
    _write_features(tmp_path, "AAA", BAR_DATE, rs_rank_252=0.10)
    series = _quarterly_growth_series(as_of=BAR_DATE, growth=0.0, accel=0.0)
    _write_income_quarter(tmp_path, "AAA", _income_quarter_rows("AAA", series=series))
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE)
    passed, result = _evaluate_r(ctx, DEFAULT_SEPA_PARAMS.composite_r)
    assert passed is False
    assert result.reason == "r.composite_below"
    assert result.value is not None and result.value < 0.55


def test_r_above_threshold_passes(tmp_path: Path) -> None:
    """Case 17 — strong rs + strong yoy -> r.ok with score >= threshold."""
    _write_features(tmp_path, "AAA", BAR_DATE, rs_rank_252=0.90)
    series = _quarterly_growth_series(as_of=BAR_DATE, growth=1.0, accel=0.2)
    _write_income_quarter(tmp_path, "AAA", _income_quarter_rows("AAA", series=series))
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE)
    passed, result = _evaluate_r(ctx, DEFAULT_SEPA_PARAMS.composite_r)
    assert passed is True
    assert result.reason == "r.ok"
    assert result.value is not None and result.value >= 0.55


def test_composite_r_score_handles_missing_accel_prior() -> None:
    """Case 18 — pure helper test: eps_yoy_prior=None -> accel term = 1.0 (neutral)."""
    score = composite_r_score(
        rs_rank_252=0.80,
        eps_yoy=0.30,
        eps_yoy_prior=None,
        weight_rs=0.5,
        weight_eps_yoy=0.3,
        weight_eps_accel=0.2,
        eps_yoy_normaliser=0.25,
    )
    # 0.5*0.80 + 0.3*(0.30/0.25 clipped to 2.0) + 0.2*1.0
    # = 0.40 + 0.3*1.2 + 0.20 = 0.96
    assert abs(score - 0.96) < 1e-9


# ===========================================================================
# Composite Q (cases 19-22)
# ===========================================================================


def test_q_no_quarterly_income_fails(tmp_path: Path) -> None:
    """Case 19 — empty quarterly parquet -> `q.no_quarterly_income`."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE)
    passed, result = _evaluate_q(ctx, DEFAULT_SEPA_PARAMS.composite_q)
    assert passed is False
    assert result.reason == "q.no_quarterly_income"


def test_q_no_sales_data_when_annual_missing(tmp_path: Path) -> None:
    """Case 20 — quarterly present but no annual income -> `q.no_sales_data`."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    series = _quarterly_growth_series(as_of=BAR_DATE)
    _write_income_quarter(tmp_path, "AAA", _income_quarter_rows("AAA", series=series))
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE)
    passed, result = _evaluate_q(ctx, DEFAULT_SEPA_PARAMS.composite_q)
    assert passed is False
    assert result.reason == "q.no_sales_data"


def test_q_below_threshold_marks_composite_below(tmp_path: Path) -> None:
    """Case 21 — weak margin + flat sales + intermittent earnings -> below threshold."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    # Quarterly with mostly negative net income to push consistency to 0.
    qseries: list[tuple[date, datetime, float, float | None]] = []
    for i in range(8):
        pe = BAR_DATE - timedelta(days=90 * (i + 1))
        accepted = datetime.combine(pe + timedelta(days=30), datetime.min.time(), tzinfo=UTC)
        qseries.append((pe, accepted, 0.5, -1_000.0))  # all losses
    _write_income_quarter(tmp_path, "AAA", _income_quarter_rows("AAA", series=qseries))
    # Annual: revenue shrinks slightly -> sales score = 0.
    _write_income_annual(
        tmp_path,
        "AAA",
        series=[
            (
                date(2022, 12, 31),
                datetime(2023, 2, 1, tzinfo=UTC),
                1_000_000.0,
            ),
            (
                date(2023, 12, 31),
                datetime(2024, 2, 1, tzinfo=UTC),
                990_000.0,
            ),
        ],
    )
    # Key metrics: margin trending down.
    _write_key_metrics(
        tmp_path,
        "AAA",
        series=[
            (date(2022, 12, 31), datetime(2023, 2, 1, tzinfo=UTC), 0.40),
            (date(2023, 12, 31), datetime(2024, 2, 1, tzinfo=UTC), 0.30),
        ],
    )
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE)
    passed, result = _evaluate_q(ctx, DEFAULT_SEPA_PARAMS.composite_q)
    assert passed is False
    assert result.reason == "q.composite_below"


def test_q_above_threshold_passes(tmp_path: Path) -> None:
    """Case 22 — strong margin + growing sales + clean earnings -> q.ok."""
    _write_features(tmp_path, "AAA", BAR_DATE)
    qseries = _quarterly_growth_series(as_of=BAR_DATE)
    _write_income_quarter(tmp_path, "AAA", _income_quarter_rows("AAA", series=qseries))
    _write_income_annual(
        tmp_path,
        "AAA",
        series=[
            (date(2022, 12, 31), datetime(2023, 2, 1, tzinfo=UTC), 800_000.0),
            (date(2023, 12, 31), datetime(2024, 2, 1, tzinfo=UTC), 1_000_000.0),
        ],
    )
    _write_key_metrics(
        tmp_path,
        "AAA",
        series=[
            (date(2022, 12, 31), datetime(2023, 2, 1, tzinfo=UTC), 0.35),
            (date(2023, 12, 31), datetime(2024, 2, 1, tzinfo=UTC), 0.40),
        ],
    )
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE)
    passed, result = _evaluate_q(ctx, DEFAULT_SEPA_PARAMS.composite_q)
    assert passed is True
    assert result.reason == "q.ok"


# ===========================================================================
# Composite helpers — direct unit coverage (cases 23-25)
# ===========================================================================


def test_margin_trend_score_levels() -> None:
    """Case 23 — margin_trend_score returns 1 / 0.5 / 0 for up / flat / down."""
    # Construct two KeyMetric-shaped instances by way of the helper.
    from canslim.data.fmp_client import KeyMetric

    def km(margin: float, *, ts: datetime) -> KeyMetric:
        return KeyMetric(
            symbol="AAA",
            period_end=ts.date(),
            period="FY",
            roe=None,
            accepted_date=ts,
            debt_to_equity=None,
            current_ratio=None,
            gross_profit_margin=margin,
            operating_profit_margin=None,
            net_profit_margin=None,
            return_on_assets=None,
        )

    ts0 = datetime(2023, 1, 1, tzinfo=UTC)
    ts1 = datetime(2024, 1, 1, tzinfo=UTC)
    up = margin_trend_score([km(0.30, ts=ts0), km(0.40, ts=ts1)], as_of=date(2024, 6, 1))
    flat = margin_trend_score([km(0.30, ts=ts0), km(0.30, ts=ts1)], as_of=date(2024, 6, 1))
    down = margin_trend_score([km(0.40, ts=ts0), km(0.30, ts=ts1)], as_of=date(2024, 6, 1))
    assert up == 1.0
    assert flat == 0.5
    assert down == 0.0


def test_earnings_consistency_full_8q_returns_max() -> None:
    """Case 24 — eight positive quarters -> 1.0 score."""
    from canslim.data.fmp_client import IncomeStatement

    rows = [
        IncomeStatement(
            symbol="AAA",
            period_end=date(2024, 6, 1) - timedelta(days=90 * i),
            accepted_date=datetime(2024, 6, 1, tzinfo=UTC) - timedelta(days=90 * i),
            period=f"Q{((i % 4) + 1)}",
            calendar_year=2024,
            fiscal_year=2024,
            eps=1.0,
            eps_diluted=1.0,
            revenue=1_000_000.0,
            net_income=100_000.0,
        )
        for i in range(8)
    ]
    score, n_pos, n_data = earnings_consistency_score(rows, as_of=date(2024, 7, 1))
    assert score == 1.0
    assert n_pos == 8
    assert n_data == 8


def test_sales_yoy_score_normalised_and_clipped() -> None:
    """Case 25 — sales_yoy_score returns normalised value clipped to [0, 2]."""
    from canslim.data.fmp_client import IncomeStatement

    rows = [
        IncomeStatement(
            symbol="AAA",
            period_end=date(2022, 12, 31),
            accepted_date=datetime(2023, 2, 1, tzinfo=UTC),
            period="FY",
            calendar_year=2022,
            fiscal_year=2022,
            eps=1.0,
            eps_diluted=1.0,
            revenue=1_000_000.0,
            net_income=100_000.0,
        ),
        IncomeStatement(
            symbol="AAA",
            period_end=date(2023, 12, 31),
            accepted_date=datetime(2024, 2, 1, tzinfo=UTC),
            period="FY",
            calendar_year=2023,
            fiscal_year=2023,
            eps=1.0,
            eps_diluted=1.0,
            revenue=1_150_000.0,  # 15% YoY
            net_income=100_000.0,
        ),
    ]
    # normaliser=0.10 -> 0.15/0.10 = 1.5 (under the 2.0 cap).
    score = sales_yoy_score(rows, as_of=date(2024, 6, 1), normaliser=0.10)
    assert score is not None
    assert abs(score - 1.5) < 1e-9


# ===========================================================================
# YAML loader + cascade integration (cases 26-28)
# ===========================================================================


def test_sepa_params_from_yaml_missing_file_returns_defaults(tmp_path: Path) -> None:
    """Case 26 — absent YAML -> dataclass defaults verbatim."""
    p = SepaParams.from_yaml(tmp_path / "nope.yaml")
    assert p == SepaParams()


def test_sepa_params_from_yaml_overrides_apply(tmp_path: Path) -> None:
    """Case 26b — partial YAML overrides only the keys present."""
    cfg = tmp_path / "sepa.yaml"
    cfg.write_text(
        """
trend_template:
  rs_rank_252_min: 0.80
composite_r:
  threshold: 0.65
""".strip(),
        encoding="utf-8",
    )
    p = SepaParams.from_yaml(cfg)
    assert p.trend_template.rs_rank_252_min == 0.80
    assert p.composite_r.threshold == 0.65
    # Untouched keys fall back to defaults.
    assert p.composite_q.threshold == 0.45


def test_sepa_cascade_t_failure_short_circuits(tmp_path: Path, canon: CanonView) -> None:
    """Case 27 — T failure halts before R / Q / canon tail."""
    _write_features(tmp_path, "AAA", BAR_DATE, ma50=200.0, ma200=80.0)  # close < ma50
    ctx = _ctx(cache_dir=tmp_path, bar_date=BAR_DATE, close=100.0)
    passed, results = SepaStrategy().evaluate_entry(ctx, canon)
    assert passed is False
    # Only the T result is appended; no R / Q / N / S / L / I.
    assert [r.name for r in results] == ["T"]


def test_scan_counters_record_gate_failure_accepts_sepa_letters() -> None:
    """Case 28 — ScanCounters tolerates SEPA letters via record_gate_failure."""
    c = ScanCounters()
    c.record_gate_failure("T")
    c.record_gate_failure("R")
    c.record_gate_failure("Q")
    # And does not raise on canon letters.
    c.record_gate_failure("C")
    c.record_gate_failure("Z")  # unknown -> no-op
    assert c.gate_T == 1
    assert c.gate_R == 1
    assert c.gate_Q == 1
    assert c.gate_C == 1


def test_audit_line_emits_sepa_block_only_when_nonzero() -> None:
    """Case 28b — to_audit_line preserves PR31 gold byte-identity when sepa=0."""
    canon_only = ScanCounters(not_alive=10, gate_C=1)
    line = canon_only.to_audit_line(date(2024, 6, 1))
    assert "sepa=" not in line  # canon-default invariance

    sepa_active = ScanCounters(not_alive=10, gate_T=3, gate_R=1)
    line2 = sepa_active.to_audit_line(date(2024, 6, 1))
    assert "sepa=(T=3 R=1 Q=0)" in line2


def test_summary_lines_always_includes_sepa_totals() -> None:
    """Sanity — total_gate_T/R/Q tokens always present for substring tests."""
    from canslim.backtest.scan_counters import summary_lines

    head, _ = summary_lines(label="IS", n_bars=10, totals=ScanCounters(gate_T=5))
    assert "total_gate_T=5" in head
    assert "total_gate_R=0" in head
    assert "total_gate_Q=0" in head


def test_quarterly_eps_yoy_pair_returns_both(tmp_path: Path) -> None:
    """Helper sanity — pair returns (latest_yoy, prior_yoy) tuple."""
    from canslim.strategy.composite_helpers import _load_quarterly_income

    series = _quarterly_growth_series(as_of=BAR_DATE, growth=1.0, accel=0.2)
    _write_income_quarter(tmp_path, "AAA", _income_quarter_rows("AAA", series=series))
    rows = _load_quarterly_income(tmp_path, "AAA")
    latest, prior = quarterly_eps_yoy_pair(rows, as_of=BAR_DATE)
    assert latest is not None
    assert prior is not None
    assert latest > prior


def _gate_results_match(results: list[GateResult], expected_names: list[str]) -> bool:
    return [r.name for r in results] == expected_names


def test_sepa_strategy_default_params_loads_yaml() -> None:
    """SepaStrategy() with no args reads config/variants/sepa.yaml or defaults."""
    s = SepaStrategy()
    # The shipped config matches the dataclass defaults so the comparison
    # is exact; if the file is ever absent the default-fallback still works.
    assert s.params.trend_template.rs_rank_252_min == 0.70
    assert s.params.composite_r.threshold == 0.55
    assert s.params.composite_q.threshold == 0.45
