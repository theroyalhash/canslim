# Changelog

All notable changes to this project are documented here.
Format: Keep a Changelog. This project follows Semantic Versioning at the
package level (`src/canslim/__init__.py`).

## [Unreleased] — PR10: Operability + Alpaca feed (closes #5, #7)

Second of five PRs along the Phase 3 critical path. Non-blocking for the
backtest itself, but ships before the Phase 5 paper-trading scaffolding
lands so that operational scripts behave well on a fresh VPS shell.

### Fixed

- **Issue #7 / Bug 10:** `feed="sip"` is no longer hardcoded in the Alpaca
  bars request. The feed is a field on `AlpacaCredentials.data_feed`
  (typed `Literal["sip", "iex"]`), defaulting to `"sip"`. Scripts resolve
  it from `ALPACA_DATA_FEED` env. New constants `DATA_FEED_SIP`,
  `DATA_FEED_IEX`, `DATA_FEED_DEFAULT`.
- **Issue #7 / Bug 10 (friendly 403):** when SIP returns 403 with
  `"subscription does not permit"` body, `AlpacaClient.get_daily_bars_page`
  now raises `HTTPClientError` with an actionable hint pointing to
  `ALPACA_DATA_FEED=iex`, moving `--end` back one day, or Algo Trader Plus.
- **Issue #5 / Bug 5 (progress):** `sync_bars` rewritten from
  `asyncio.gather` to `as_completed` and now emits a progress log every
  N completed symbols (`--progress-every`, default 500). `build_universe`
  upgraded so its existing profile-progress log carries the same fields.
  Both logs include `n_done`, `n_total`, `n_err`, `elapsed_s`,
  `rate_per_sec`, `eta_s` — the operator sees throughput and ETA without
  shelling into the VPS to inspect process state.

### Added

- `scripts/_bootstrap.compute_progress(...)` — pure function returning the
  six progress fields from a monotonic-clock start. Used by both scripts.
- `scripts/_bootstrap._log_progress(...)` — thin wrapper that emits a
  structlog line with the computed fields.
- `tests/test_progress.py` — 5 cases: basic rate+ETA, zero elapsed,
  n_done==n_total, overcount cap, negative-elapsed defense (clock skew).
- `tests/test_alpaca_client.py` additions: `feed=iex` is forwarded in URL
  params; SIP 403 surfaces the actionable error message.
- `.env.example`: documents `ALPACA_DATA_FEED=sip` with the trade-offs.

### Changed

- `sync_bars --end` defaulting to today now logs a `feed_advisory` warning
  when `data_feed=sip` so VPS operators see the SIP-on-recent-bars
  limitation up front rather than via 6023 simultaneous 403s.
- `--progress-every` CLI flag on both `sync_bars` and `build_universe`
  (default 500). Equal cadence keeps logs uniform between the two scripts.

### Local validation

- `ruff check` + `ruff format --check`: clean
- `mypy --strict`: 51 source files, no issues
- `pytest`: 149 passed (+7 new), coverage 89.08%

### Deliberately deferred

- Auto-fallback from SIP to IEX for the last 1-2 days when SIP returns 403
  was listed as a nice-to-have in issue #7. NOT implemented: mixing SIP
  bars (consolidated, all-exchange volume) and IEX bars (~5-10% of SIP
  volume) in one parquet would silently distort RS/AD/breakout-volume
  signals downstream. Explicit operator choice via `ALPACA_DATA_FEED` is
  safer; we can revisit when paper trading needs same-day bars (Phase 5).

## [pr9] — PR9: Universe data integrity (closes #6, #8)

Post-GATE clean-up before Phase 3 backtest can run on clean data.

### Fixed

- **Issue #8 / Bug 11:** `AlpacaClient.list_assets` now strips the
  `_DELISTED` / `_DEFUNCT` / `_SUSPENDED` suffix that Alpaca attaches to
  delisted ticker rows. Without this we lose ~63 survivorship rows and
  `sync_bars` 400-fails on each tagged symbol. Exposed as
  `canslim.data.alpaca_client.normalise_alpaca_symbol` (idempotent on
  clean symbols) so other call sites can reuse the same rule.
- **Issue #6 / Bug 9 (CUSIP / CVR / ESC):** `classify_security` now hard-
  rejects symbols that contain digits (`0029900E0`, CUSIP fragments) or
  non-equity tokens (CVR / ESC / CNT / CCV / ESCR), and enforces a
  US-equity ticker shape `^[A-Z]{1,5}(?:[.-][A-Z])?$`. Six-plus-letter
  symbols and weird separators are rejected as `symbol.non_ticker_shape`.
  Name keyword list extended with `Contingent`, `Escrow`, `Holdback`,
  `Liquidation Trust`.
- **Issue #6 / Bug 9 (class shares profiles):** `FMPClient.profile` now
  transparently retries the dash variant (`BF-A`) when the canonical dotted
  form (`BF.A`) returns an empty payload. The returned `CompanyProfile`
  pins `symbol` back to the originally-requested form. Allowlist extended
  with CRD.A/B, GTN.A, UHAL.B, WSO.B, BIO.B, CWEN.A.
- **Drive-by (classifier readability):** `_symbol_is_junk` refactored to a
  `(predicate, reason)` table; cyclomatic count stays low as new junk
  signals get added.

### Added

- `tests/test_normalise_alpaca_symbol.py` — 8 cases covering tagged forms,
  idempotence, and clean-symbol pass-through.
- `tests/test_security_filter.py` additions: 10 CUSIP / CVR placeholder
  cases, name-keyword cases for Contingent / Escrow / Liquidation, 9
  class-share regression cases (BF.A / MOG.A / CRD.A / GTN.A / UHAL.B /
  WSO.B etc must stay common-stock), shape-rejection test.
- `tests/test_fmp_client.py` additions: three cases for the `.` -> `-`
  profile fallback (success path, both-empty fallthrough, no-dot no-retry).
- `tests/test_alpaca_client.py` addition: list_assets strips `_DELISTED`
  and `_DEFUNCT` suffixes (Bug 11 contract test).

### Local validation

- `ruff check` + `ruff format --check`: clean
- `mypy --strict`: 50 source files, no issues
- `pytest`: 141 passed (+38 new), coverage 88.70% on Phase 2 core

### After merge — owner action

1. Re-run `python -m scripts.build_universe --out data/universe/universe.parquet`.
   Expect ~6-8k universe rows, no CUSIP placeholders, +63 `_DELISTED`
   tickers restored, BF.A/MOG.A/etc now have FMP profiles populated.
2. Incremental `python -m scripts.sync_bars` to pull bars for the newly-
   visible delisted symbols.
3. `python -m scripts.verify_universe` — expected `n_truly_delisted ≈ 900`,
   GATE still PASS.

## [0.1.0+pr4] — Phase 2 GATE Fixes (Bugs 1-8 from issue #3 + owner notes)

Real-world Phase 2 GATE run on VPS revealed bugs not covered by sandbox
fixture tests. This PR fixes Bugs 1–4 + 6–8; the gap at #5 was not
assigned in the owner brief. Bug 7 is a structural redesign of the
universe pipeline.

### Fixed

- **Bug 1 (issue #3):** `AlpacaCredentials` now defaults to the paper trading
  endpoint per SPEC § Phase 2-5. Paper and live URLs are constants:
  `TRADING_BASE_PAPER`, `TRADING_BASE_LIVE`. Both `scripts/build_universe.py`
  and `scripts/sync_bars.py` read `ALPACA_TRADING_BASE` from env (defaults
  to paper) and log the resolved endpoint at startup.
- **Bug 2 (issue #3):** `scripts/_bootstrap.py` autoloads `.env` from the
  repo root and CWD. `python-dotenv==1.0.1` is now an explicit runtime
  dependency. Cron / systemd / fresh-shell runs no longer need
  `set -a; source .env`. Typed helpers `require_env`, `get_env_int`,
  `get_env_str` for clean failures.
- **Bug 3 (rate limiter):** `canslim._http` now has two distinct guards:
  `ConcurrencyLimiter` (semaphore, capped parallelism — the previous misnamed
  `RateLimiter`) and `TokenBucketRateLimiter` (real requests-per-second cap
  backed by `aiolimiter`). The FMP client stacks both; defaults track FMP
  Starter (4 req/sec, burst 8 ≈ 80% of the 300/min cap). Tunable via env
  `FMP_RATE_PER_SEC`, `FMP_BURST`. Alpaca client also gets a rate limit
  default (3 req/sec, burst 6). `RateLimiter` kept as a back-compat alias.
- **Bug 3 (Retry-After):** `request_with_retry` honours the `Retry-After`
  header on 429 (parsed as seconds, capped at 120s) before tenacity's
  exponential backoff. Falls back to jittered backoff when the header is
  missing or malformed.
- **Bug 4 (failure isolation):** `build_universe._fetch_profile_isolated`
  and `sync_bars._sync_one_isolated` wrap each per-symbol task in
  try/except, returning `(symbol, result, err)` tuples. Previously a single
  failing coroutine propagated out of `asyncio.as_completed`, exited the
  `async with` block, closed the underlying `httpx.AsyncClient`, and
  cascaded "client has been closed" on every other in-flight task.
- **Bug 6 (SPAC + junk filter):** New module
  `canslim.universe.security_filter` rejects SPAC units (AACQU, APXTU),
  warrants (X.W), rights (X.R), preferred shares (ACGLP, BAC-PA, X.PRB),
  depositary shares, debentures, and trusts. Three-layer detection:
  FMP `securityType` / `assetSubType` -> symbol pattern -> name keyword.
  Allow-list for legitimate class shares (BRK.A/B, BF.A/B, GEF.B, etc.).
  Wired into `apply_static_filters` when `canon.universe.exclude_spac=true`
  AND into `build_universe`'s pre-FMP symbol prefilter to save FMP credits.
- **Bug 7 (universe metric redesign):** `apply_static_filters` no longer
  drops symbols by `min_market_cap_usd`, `max_market_cap_usd`, or any other
  numeric predicate. Those filters were silently removing truly-delisted
  tickers, since FMP reports `marketCap = 0` for them after delisting.
  Numeric mcap / price / volume gating is now a PIT predicate in the
  backtest engine (Phase 3), computed daily from bars + fundamentals.
  New script `scripts/verify_universe.py` implements the correct Phase 2
  GATE: count symbols whose `last_bar_date < end_date - 30 days` against
  the bars cache; PASS at >= 500.
- **Bug 8 (empty profiles visibility):** `build_universe` logs sample
  symbols and error reasons for the 18% of FMP `profile()` calls that
  return empty / fail. This makes it actionable to decide whether the
  misses are junk or real.
- **Off-by-month in `pit_eligible` IPO seasoning:** the cutoff calculation
  `date(year - min_months//12, max(1, month - min_months%12), 1)` produced
  the wrong month on year-boundary subtractions (e.g. 2024-12 minus 12
  months yielded 2023-01 instead of 2023-12). Replaced with total-month
  arithmetic.

### Added

- `scripts/_bootstrap.py` — shared env loader for scripts.
- `scripts/verify_universe.py` — Phase 2 GATE checker.
- `canslim.universe.security_filter` — junk-security classifier with
  multi-signal detection + allow-list.
- `canslim._http.TokenBucketRateLimiter` and `ConcurrencyLimiter` — split
  the previous misnamed `RateLimiter` into the two distinct guards.
- Tests:
  - `tests/test_security_filter.py` — fixture cases for legitimate common
    stock + junk securities + edge cases. Three Hypothesis property tests
    (no false positives on short tickers, never reject class shares,
    always reject unit-suffix tickers).
  - `tests/test_http.py` — concurrency limiter cap, token-bucket sustained
    rate, zero-rate disabled fast path, `Retry-After` parsing (valid /
    missing / malformed / capped), retry exhaustion semantics.
  - `tests/test_universe.py` — new cases: SPAC unit rejection by symbol,
    preferred depositary rejection, mcap filter no longer drops symbols.

### Changed

- `pyproject.toml`: added `python-dotenv==1.0.1`, `aiolimiter==1.2.1` to
  runtime deps. Coverage scope tightened via `omit` on Phase 3+ stub
  modules (cleaner output, no spurious "module not imported" warnings).
- `.env.example`: documents `ALPACA_TRADING_BASE`, `FMP_RATE_PER_SEC`,
  `FMP_BURST`.
- `README.md`: new sections on universe build vs PIT predicates, junk
  security classifier, rate limiting + retries, updated bootstrap script
  examples including `verify_universe`.

### Local validation

- `ruff check`: clean
- `ruff format --check`: 54 files already formatted
- `mypy --strict`: 49 source files, no issues
- `pytest`: 103 passed, coverage 87.80% on core (Phase 2 GATE >= 75%)

### Phase 2 GATE (re-attempt)

- [x] Bugs 1, 2, 3, 4, 6, 7, 8 fixed and tested
- [ ] Owner re-runs `build_universe` on VPS (should now hit ~6–8k common
      stock candidates, no SPAC junk).
- [ ] Owner runs `sync_bars` against the new universe.
- [ ] Owner runs `verify_universe` — PASS at `n_truly_delisted >= 500`.

### Follow-ups (not in this PR per owner directive)

- Reconciliation of `canon.yaml` 107 vs SPEC's stated 84 parameters: open
  as a separate `canon-change/` PR after this merges, since it is a
  content change rather than refactor.

## [0.1.0+phase-2] — Phase 2 Data Layer + Universe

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
