# canslim

Production-ready swing trading bot on US equities via Alpaca.
Single-strategy, long-only, canonical O'Neil CAN SLIM with pattern
detection and pyramiding. LLM-augmented scoring is optional (Phase 7).

Targets: live Calmar 1.5+ baseline, 3.0+ stretch with LLM.

> Source of truth: [`SPEC.md`](./SPEC.md).
> Canon parameters: [`config/canon.yaml`](./config/canon.yaml) — IMMUTABLE in feature PRs.

---

## Roadmap & Status

| Phase | Description | Target | Status |
|-------|-------------|--------|--------|
| 1     | Skeleton — repo structure, CI green, stubs | 1-2 days | done (#1) |
| 2     | Data layer + universe (active + inactive) | 1-2 days | in progress (this PR) |
| 3     | Canonical backtest (all gates, walk-forward) | 2-3 days | not started |
| 4     | Infrastructure (VPS, Docker, Postgres, Redis, TG bot, EOD scheduler) | 1-2 days | not started |
| 5     | Paper trading | 90 days | not started |
| 6     | Live ($10k start, scale via TG) | ongoing | not started |
| 7     | LLM augmentation (gated on Phase 6 success) | optional | not started |

Phase gates are enforced — no Phase N+1 until Phase N GATE passes.

## Three Laws (recap)

1. ПРОСТОТА — minimal abstractions; file > 400 lines = decompose.
2. ЧИСТЫЙ КОД — ruff + mypy --strict + pytest green on every PR.
3. ЧЕСТНОСТЬ > ПРОГРЕСС — if Calmar drops, surface it; failed gate = MDG.

## Local development

```bash
# Install uv (https://docs.astral.sh/uv/)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Create venv and install (incl. dev deps)
uv venv .venv
. .venv/bin/activate
uv pip install -e ".[dev]"

# Run the gates: ruff + mypy + pytest
ruff check src tests
ruff format --check src tests
mypy
pytest
```

## Repository structure

```
canslim/
  config/                  canon.yaml (IMMUTABLE), local.yaml (gitignored)
  src/canslim/             package root
    data/                  alpaca_client, fmp_client, bars, fundamentals, earnings
    universe/              builder (active + inactive, filters)
    strategy/              gates (C/A/S/L/I), market_state (M), patterns,
                           rs_rating, ad_rating, signals, strategy, pyramiding
    backtest/              engine, walkforward, metrics, cost
    portfolio/             sizing, risk
    live/                  runner (EOD), reconciler
    tg/                    bot, capital (/deposit governance)
    audit/                 cycle (14-day), mdg (report builder)
  tests/                   pytest, coverage gate lifts in Phase 2
  scripts/
  audit_reports/
  infra/                   Dockerfile, docker-compose.yml
  .github/workflows/ci.yml
  pyproject.toml
  SPEC.md
  CHANGELOG.md
```

## Data layer & cache (Phase 2)

All Alpaca and FMP traffic is cache-first. Hot-path (backtest engine, EOD
signal runner) reads from local parquet caches; the HTTP clients exist only
to build and refresh those caches via scripts.

### Cache layout

```
data/
  bars/
    {SYMBOL}.parquet              OHLCV with split adjustment
  fundamentals/
    earnings_calendar.parquet     symbol -> next earnings date
  universe/
    universe.parquet              survivorship-free universe snapshot
```

All of `data/` is gitignored. On the VPS we mount `/home/ubuntu/canslim_data/`
into the container at `/app/data` (read-only in production paths, read-write
in maintenance scripts).

### Survivorship-free universe (v1 lesson)

Alpaca's `/v2/assets` does not expose an explicit delisting date. We derive
each inactive asset's last-tradable date from the **last bar in its OHLCV**
fetched from Alpaca. The PIT eligibility rule used by the backtest is:

```
symbol eligible at bar_date d  iff  active
                                  OR (inactive AND last_bar_date(symbol) >= d)
```

This fixes the v1 mistake of using only `status=active`, which leaked ~0.4
Calmar of survivorship bias.

### Point-in-Time (PIT) anchoring (v1 lesson)

Fundamentals (income statements, key metrics) are PIT-correct **only when
anchored by `acceptedDate`** (FMP's SEC submission timestamp). Using
`fillingDate` (day precision) or the period-end `date` (fiscal end) leaks
future information. Hard-baked in `canslim.data.fundamentals`; verified by
Hypothesis property tests in `tests/test_fundamentals_pit.py`.

### Bootstrap scripts

Run on the VPS after `.env` is in place:

```bash
# 1. Initial bars cache (one-time, can be parallelised)
python -m scripts.sync_bars \
    --start 2015-01-01 --end $(date +%F) \
    --symbols-file data/universe/symbols.txt

# 2. Build the survivorship-free universe parquet
python -m scripts.build_universe \
    --out data/universe/universe.parquet
```

Neither script accepts secrets via CLI — they read from env vars.

## Operational rules

- Never push to `main`. Only PRs. Owner reviews by hand.
- VPS never auto-pulls. Owner-triggered deploy only.
- `config/capital.yaml` is TG-only.
- Every PR carries: code + tests + CHANGELOG entry + smoke results.
- Secrets via env / `.env` (gitignored) / GitHub secrets.
- Docker: `--user $(id -u):$(id -g)` mandatory.
- `client_order_id` prefix `csm_` since PR #1.

## Honest targets (from SPEC)

| Stage | Realistic Calmar | Success criterion |
|-------|------------------|-------------------|
| Phase 3 canonical | 1.0+ | Do not celebrate > 1.0 — hunt for a bug |
| Phase 5 paper 90d | 1.5-2 | 30-40% decay vs backtest is normal |
| Phase 6 live 90d sustained | 2+ | SUCCESS, scale up |
| Phase 7 LLM stretch | 3+ | Only if A/B beats canon by >= 20% |

v1 floor: Calmar 1.06 on full canon. v2 below 1.0 = regression vs v1 = MDG.
