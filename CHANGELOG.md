# Changelog

All notable changes to this project are documented here.
Format: Keep a Changelog. This project follows Semantic Versioning at the
package level (`src/canslim/__init__.py`).

## [Unreleased] — Phase 2 Data Layer + Universe

### Added
- `canslim._http` — shared retry/rate-limit primitives (tenacity + httpx).
  Exponential backoff on 429 and 5xx; `HTTPClientError` for non-retryable 4xx.
- `canslim.data.alpaca_client.AlpacaClient` — async REST client with:
  - `list_assets(status)` and `list_all_assets()` (merges active + inactive
    with dedup); survivorship-free baseline.
  - `get_daily_bars{_page}(symbol, start, end, adjustment='split')` with
    pagination, 404 -> empty, configurable concurrency cap.
  - `derive_last_bar_date(...)` to compute each inactive asset's effective
    delisting date from its last OHLCV bar.
- `canslim.data.fmp_client.FMPClient` — async `/stable` client:
  - `income_statement(symbol, period='quarter'|'annual')` returning rows
    sorted ascending by `acceptedDate` (the PIT anchor).
  - `key_metrics_annual` + `ratios_annual` fallback merged in
    `annual_roe_series` per SPEC § A-gate a3.
  - `earnings_calendar(start, end)` with auto-batching into ~3-month windows.
  - `profile(symbol)` returning `CompanyProfile` (marketCap, sector,
    industry, ipoDate, isEtf, isAdr).
- `canslim.data.bars` — parquet cache (polars):
  `load_bars`, `write_bars`, `merge_bars`, `last_cached_date`,
  `bars_to_frame`. PIT slicing via `end=` parameter.
- `canslim.data.fundamentals` — PIT accessors **anchored by `acceptedDate`**
  (v1 lesson): `quarterly_eps_yoy`, `quarterly_yoy_acceleration`,
  `annual_eps_cagr_3y`, `ttm_eps_yoy`, `latest_roe`.
- `canslim.data.earnings` — earnings calendar parquet + `next_earnings_after`,
  `in_blackout`.
- `canslim.universe.builder` — `enrich`, `apply_static_filters`,
  `pit_eligible`, `save_universe`, `load_universe`. ETF/REIT/SPAC exclusion,
  exchange/asset-class filtering, market-cap range, IPO seasoning.
- Scripts:
  - `scripts/sync_bars.py` — incremental bars sync from env credentials.
  - `scripts/build_universe.py` — end-to-end universe build pipeline; logs a
    warning if `n_inactive < 500` (Phase 2 GATE).
- Tests (57 total):
  - `test_fundamentals_pit.py` — fixture-based PIT correctness +
    **Hypothesis property tests** (`no-future-leak` invariants on
    quarterly YoY, TTM YoY, annual CAGR; 200+ random examples per property).
  - `test_bars_cache.py` — roundtrip, PIT slicing, merge dedup.
  - `test_alpaca_client.py` — pytest-httpx mocks for assets, pagination,
    404, auth failures, `derive_last_bar_date`.
  - `test_fmp_client.py` — pytest-httpx mocks for income statement
    parsing, ROE fallback, calendar batching, profile.
  - `test_universe.py` — enrich + static filters + survivorship-free PIT
    eligibility + IPO seasoning + parquet roundtrip.
  - `test_earnings.py` — calendar PIT semantics, blackout window, parquet I/O.

### Changed
- `pyproject.toml`: added `hypothesis`, `pytest-httpx`, `freezegun` dev deps.
- Coverage gate raised to 75% on the Phase 2 core scope
  (`canslim.data`, `canslim.universe`, `canslim._http`, `canslim.config`,
  `canslim.portfolio.sizing`). Phase 3+ stubs deliberately excluded until
  they ship. Current: **86%**.

### Phase 2 GATE checklist
- [x] Alpaca client (assets active+inactive, bars w/ pagination, retries).
- [x] FMP `/stable` client (income, key-metrics + ratios fallback, calendar,
      profile).
- [x] Bars parquet cache with PIT slicing.
- [x] PIT accessors anchored by `acceptedDate`.
- [x] Survivorship-free universe with derived last-bar-date.
- [x] Hypothesis property tests for no-future-leak invariants.
- [x] Coverage >= 75% on core.
- [x] `ruff` + `ruff format` + `mypy --strict` + `pytest` green locally.
- [ ] Owner runs `scripts/build_universe.py` on VPS and confirms
      `n_inactive >= 500` (the only step that needs live FMP/Alpaca creds).

## [0.1.0] — Phase 1 Skeleton

### Added
- Monorepo skeleton per SPEC: `src/canslim/{data,universe,strategy,backtest,portfolio,live,tg,audit}`.
- `config/canon.yaml` with full set of canonical parameters (book values).
- `config/local.yaml.example` and `.env.example` templates.
- `pyproject.toml` with pinned runtime + dev dependencies (uv-managed).
- Ruff (lint + format) and mypy `--strict` configuration.
- pytest scaffolding with smoke tests covering: package import, canon YAML load,
  gate stub signatures, position sizing helper, Calmar helper.
- `infra/Dockerfile` (multi-stage, non-root, uv-based) and
  `infra/docker-compose.yml` (app + postgres + redis with healthchecks).
- `.github/workflows/ci.yml` — ruff + format + mypy strict + pytest on push/PR.
- Stub modules for all SPEC components with typed signatures and
  `NotImplementedError`/`False` returns. No business logic.
- `SPEC.md` checked in as the source of truth.
- `README.md` with roadmap + status tracker.

### Notes
- Branch protection on `main` is not enforced server-side: GitHub free tier
  does not support branch protection or rulesets on private personal repos.
  PR-only discipline is enforced by process between owner and agent.
- canon.yaml currently lists 107 fields; SPEC says 84. Extras are pattern
  sub-fields and rating thresholds expanded for clarity. To be reconciled
  with owner before Phase 2.
- Package layout uses `src/canslim/strategy/` instead of SPEC's
  `src/canslim/canslim/` to avoid double-nested package paths. Same modules,
  cleaner imports. To be confirmed by owner in this PR review.

### Phase 1 GATE
- CI green (ruff + format + mypy strict + pytest).
- Repo structure matches SPEC (with two flagged deviations above).
- Owner merges this PR -> Phase 1 done.
