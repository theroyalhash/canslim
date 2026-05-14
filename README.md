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

# Run the full CI suite locally (mirrors .github/workflows/ci.yml exactly):
make ci-local

# Individual steps if you only want one:
make lint          # ruff check src tests
make format-check  # ruff format --check src tests
make typecheck     # mypy   (NO ARGS — see warning below)
make test          # pytest -v
```

**Important:** `mypy` must be invoked WITHOUT arguments. The scope is
defined in `pyproject.toml` via `[tool.mypy] files = ["src", "tests"]`,
and CI runs `mypy` exactly that way. Running `mypy src` locally silently
skips test-file errors and is the reason PR13 / PR15 missed 27 pre-existing
mypy issues that only surfaced on CI. Use `make typecheck` (or bare `mypy`)
to stay in sync.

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

### Universe build vs PIT predicates (post Bug 7 fix)

Numeric filters — `min_market_cap`, `min_price`, `min_dollar_volume`,
`min_avg_shares` — used to live in `build_universe`. They were silently
dropping truly-delisted tickers, since FMP reports `marketCap = 0` for those
after delisting, and the static $300M floor excluded them. PIT mcap on a
historical bar_date is a different number entirely.

Fix:

  - `build_universe` only applies non-numeric, mechanical filters:
    `exchange`, `asset_class == us_equity`, `not ETF/REIT/ADR/SPAC`, junk-
    security exclusion (`security_filter.classify_security`).
  - Numeric mcap/price/volume gating moves into the Phase 3 backtest engine,
    computed PIT from cached bars + fundamentals on each `bar_date`.
  - The Phase 2 GATE "n_truly_delisted ≥ 500" is checked by a separate
    script, `scripts/verify_universe.py`, which counts symbols with
    `last_bar_date < end_date - 30 days` after `sync_bars` populates the
    bars cache.

### Junk-security classifier (`security_filter`)

Alpaca and FMP return SPAC units (AACQU), warrants (X.W), rights (X.R),
preferred shares (BAC-PA, ACGLP), depositary shares, and floating-rate notes
in the same `/v2/assets` and `/stable/profile` responses as common stock.
The CAN SLIM universe is common stock only.

`canslim.universe.security_filter` rejects these with three signal layers:

  1. FMP `securityType` / `assetSubType` if present and non-common.
  2. Symbol pattern: trailing-letter and dotted/dashed conventions.
  3. Name keyword: Unit / Warrant / Right / Depositary / Preferred /
     Floating Rate / Subordinated / Debenture / Capital Trust / SPAC.

Low market cap and `isActivelyTrading=false` are deliberately NOT signals —
they produce too many false positives on legitimate small-caps and recently-
halted common stock.

### Rate limiting + retries (`canslim._http`)

For FMP Starter (300 req/min) and Alpaca (200 req/min) we stack two guards:

  - `ConcurrencyLimiter` caps simultaneous in-flight requests (was the only
    guard before; misnamed as a rate limiter, fixed in Bug 3).
  - `TokenBucketRateLimiter` caps sustained requests-per-second with a burst
    capacity, backed by `aiolimiter`.

On HTTP 429 we honour the `Retry-After` header when present (capped at 120s);
otherwise fall back to exponential backoff + jitter. Tunable via env:
`FMP_RATE_PER_SEC` (default 4), `FMP_BURST` (default 8).

### Point-in-Time (PIT) anchoring (v1 lesson)

Fundamentals (income statements, key metrics) are PIT-correct **only when
anchored by `acceptedDate`** (FMP's SEC submission timestamp). Using
`fillingDate` (day precision) or the period-end `date` (fiscal end) leaks
future information. Hard-baked in `canslim.data.fundamentals`; verified by
Hypothesis property tests in `tests/test_fundamentals_pit.py`.

### Bootstrap scripts

The scripts autoload `.env` from the repo root — no `set -a; source .env`
needed. Cron and systemd run them directly.

```bash
# 1. Build the survivorship-free universe parquet
python -m scripts.build_universe \
    --out data/universe/universe.parquet

# 2. Bars cache (one-time backfill 2015..today; uses the universe symbols)
python -m scripts.sync_bars \
    --start 2015-01-01 --end $(date +%F) \
    --symbols-file data/universe/symbols.txt

# 3. Fundamentals cache (income statements, key-metrics, ratios)
python -m scripts.sync_fundamentals \
    --symbols-file data/universe/symbols.txt \
    --cache-dir data

# 4. Phase 2 GATE check: did we capture enough real delistings?
python -m scripts.verify_universe \
    --universe data/universe/universe.parquet \
    --cache-dir data \
    --end $(date +%F)
```

### Fundamentals cache (per-endpoint, PR12)

`scripts/sync_fundamentals.py` pulls four FMP `/stable` endpoints per
symbol and writes them to per-endpoint parquet directories:

```
data/fundamentals/
  income_quarter/{SYMBOL}.parquet
  income_annual/{SYMBOL}.parquet
  key_metrics_quarter/{SYMBOL}.parquet
  ratios_quarter/{SYMBOL}.parquet
```

Deliberate design points (see `canslim.data.fundamentals_cache`):

- **Per-endpoint, not denormalised.** Each endpoint carries its own
  `acceptedDate`; collapsing them into one row would either silently
  pick the slowest PIT timestamp (look-ahead) or sprout per-column
  timestamps (ugly schema, easy to filter wrong). Joins move into the
  backtest engine as a lazy `pl.scan_parquet` per endpoint.
- **PIT anchor = `acceptedDate`** (SEC submission timestamp). If FMP
  omits it (occasional on pre-2010 rows) the cache marks
  `pit_estimated=True` and falls back to `period_end + 45 days`. The
  45-day window is a conservative upper bound on the SEC 10-Q filing
  deadline; erring late biases the backtest toward learning facts late,
  never early.
- **Restatements preserved.** Dedup key is
  `(symbol, period_end, period_type, accepted_date)`. A restated row
  emits a new `accepted_date` and is kept alongside the original — the
  PR13 `fundamentals.as_of` helper does the latest-accepted lookup at
  query time, tiebreaking `pit_estimated=False` over
  `pit_estimated=True` when both rows are eligible at the same
  `bar_date`.
- **Forward earnings-calendar is NOT here.** Bulk historical calendar
  lives in `data/earnings.py` (PR2). A per-symbol forward fetcher will
  ship alongside live order management in Phase 5.

Rate-limited via the existing token bucket (`FMP_RATE_PER_SEC=4`,
`FMP_BURST=8`). 5750 symbols × 4 endpoints ≈ 75 minutes on Starter plan.

Required env vars: `ALPACA_API_KEY`, `ALPACA_SECRET_KEY`, `FMP_API_KEY`.
Optional: `ALPACA_TRADING_BASE` (default paper), `FMP_RATE_PER_SEC`,
`FMP_BURST`. See `.env.example`.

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
