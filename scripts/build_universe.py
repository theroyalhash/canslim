"""Build the survivorship-free universe parquet from Alpaca + FMP.

Usage:
  python -m scripts.build_universe --out data/universe/universe.parquet

Reads credentials and tunables from `.env` (autoloaded). Required:
  ALPACA_API_KEY, ALPACA_SECRET_KEY, FMP_API_KEY
Optional:
  ALPACA_TRADING_BASE   (default: paper)
  FMP_RATE_PER_SEC      (default: 4)
  FMP_BURST             (default: 8)

What this script does (post Bug 6 + Bug 7):
  1. Pull active + inactive assets from Alpaca.
  2. Pre-filter to canon exchanges + asset_class == us_equity.
  3. For each remaining symbol, pull /stable/profile from FMP with proper
     rate limiting and per-task error isolation (Bug 3 + Bug 4).
  4. Apply non-numeric canon filters: ETF/ADR/REIT/SPAC + junk-security
     classifier (units, warrants, preferreds, depositary, etc).
  5. Persist parquet. Numeric filters (mcap/price/volume) are NOT applied
     here \u2014 they are PIT predicates evaluated by the backtest engine.

The Phase 2 GATE metric `n_truly_delisted >= 500` is checked by a separate
script, `scripts/verify_universe.py`, after `sync_bars` has populated the
bars cache.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import structlog

from canslim.config import load_canon
from canslim.data.alpaca_client import (
    TRADING_BASE_DEFAULT,
    AlpacaClient,
    AlpacaCredentials,
)
from canslim.data.bars import last_cached_date
from canslim.data.fmp_client import CompanyProfile, FMPClient, FMPCredentials
from canslim.universe.builder import (
    apply_static_filters,
    enrich,
    save_universe,
    to_frame,
)
from canslim.universe.security_filter import classify_security
from scripts._bootstrap import (
    _log_progress,
    get_env_int,
    get_env_str,
    load_env,
    require_env,
)

log = structlog.get_logger(__name__)

EMPTY_PROFILE_LOG_SAMPLE = 25
PROFILE_PROGRESS_EVERY = 500


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Build canslim survivorship-free universe.")
    p.add_argument("--out", type=Path, default=Path("data/universe/universe.parquet"))
    p.add_argument("--cache-dir", type=Path, default=Path("data"))
    p.add_argument("--fmp-concurrency", type=int, default=4)
    p.add_argument(
        "--progress-every",
        type=int,
        default=PROFILE_PROGRESS_EVERY,
        help="Emit FMP profile progress log every N completed (default: 500).",
    )
    return p.parse_args(argv)


async def _fetch_profile_isolated(
    client: FMPClient,
    symbol: str,
) -> tuple[str, CompanyProfile | None, str | None]:
    """Fetch one profile; capture any error so it doesn't kill the gather pool.

    Bug 4 fix: previously a single failing task propagated out of
    `as_completed`, exited the `async with FMPClient(...)` block, and closed
    the underlying httpx client — cascading 'client has been closed' on all
    other in-flight tasks. We now contain failures to the failing symbol.
    """
    try:
        prof = await client.profile(symbol)
        return symbol, prof, None
    except Exception as e:
        return symbol, None, f"{type(e).__name__}: {e}"


async def _gather_profiles(
    client: FMPClient,
    symbols: list[str],
    profiles: dict[str, CompanyProfile],
    errors: dict[str, str],
    *,
    progress_every: int = PROFILE_PROGRESS_EVERY,
) -> None:
    """Run isolated profile fetches and accumulate into `profiles` / `errors`."""
    tasks = [_fetch_profile_isolated(client, s) for s in symbols]
    total = len(tasks)
    started = time.monotonic()
    for completed, fut in enumerate(asyncio.as_completed(tasks), start=1):
        sym, prof, err = await fut
        if prof is not None:
            profiles[sym] = prof
        elif err is not None:
            errors[sym] = err
        if completed % progress_every == 0:
            _log_progress(
                "build_universe.profile_progress",
                n_done=completed,
                n_total=total,
                n_err=len(errors),
                started_monotonic=started,
            )


async def _amain(argv: list[str]) -> int:
    args = _parse_args(argv)
    load_env()

    api_key = require_env("ALPACA_API_KEY")
    secret = require_env("ALPACA_SECRET_KEY")
    fmp_key = require_env("FMP_API_KEY")
    trading_base = get_env_str("ALPACA_TRADING_BASE", default=TRADING_BASE_DEFAULT)
    fmp_rate = get_env_int("FMP_RATE_PER_SEC", default=4)
    fmp_burst = get_env_int("FMP_BURST", default=8)

    log.info(
        "build_universe.start",
        out=str(args.out),
        alpaca_endpoint=trading_base,
        fmp_rate_per_sec=fmp_rate,
        fmp_burst=fmp_burst,
    )

    canon = load_canon()
    started = datetime.now()

    alpaca_creds = AlpacaCredentials(
        api_key=api_key,
        secret_key=secret,
        trading_base=trading_base,
    )
    fmp_creds = FMPCredentials(api_key=fmp_key)

    async with AlpacaClient(alpaca_creds) as alpaca:
        assets = await alpaca.list_all_assets()
    log.info(
        "build_universe.assets",
        n_total=len(assets),
        n_active=sum(1 for a in assets if a.status == "active"),
        n_inactive=sum(1 for a in assets if a.status == "inactive"),
    )

    last_bar_dates = {a.symbol: last_cached_date(args.cache_dir, a.symbol) for a in assets}

    # Pre-filter by exchange + asset_class to avoid burning FMP credits on junk.
    exchanges_upper = {str(x).upper() for x in canon["universe"]["exchanges"]}
    assets = [
        a for a in assets if a.exchange.upper() in exchanges_upper and a.asset_class == "us_equity"
    ]
    log.info("build_universe.assets_pre_filtered", n_kept=len(assets))

    # Symbol-level early rejection BEFORE we burn FMP requests on obvious junk.
    # security_type=None at this stage (we don't have profile yet); rejection
    # comes from symbol + name patterns only.
    pre_junk: Counter[str] = Counter()
    common_candidates: list = []
    for a in assets:
        cls = classify_security(symbol=a.symbol, name=a.name, security_type=None)
        if cls.is_common_stock:
            common_candidates.append(a)
        else:
            pre_junk[cls.reason] += 1
    log.info(
        "build_universe.symbol_prefilter",
        n_kept=len(common_candidates),
        n_dropped=sum(pre_junk.values()),
        reasons=dict(pre_junk.most_common(10)),
    )
    assets = common_candidates

    # Pull FMP profiles with bounded concurrency + token-bucket rate limit.
    profiles: dict[str, CompanyProfile] = {}
    errors: dict[str, str] = {}

    async with FMPClient(
        fmp_creds,
        max_concurrent=args.fmp_concurrency,
        rate_per_sec=fmp_rate,
        burst=fmp_burst,
    ) as fmp:
        await _gather_profiles(
            fmp,
            [a.symbol for a in assets],
            profiles,
            errors,
            progress_every=args.progress_every,
        )

    n_empty = len(assets) - len(profiles) - len(errors)
    sample_errors = list(errors.items())[:EMPTY_PROFILE_LOG_SAMPLE]
    sample_empty = [
        a.symbol for a in assets if a.symbol not in profiles and a.symbol not in errors
    ][:EMPTY_PROFILE_LOG_SAMPLE]
    log.info(
        "build_universe.profiles",
        n_profiles=len(profiles),
        n_errors=len(errors),
        n_empty=n_empty,
        sample_errors=sample_errors,
        sample_empty_profiles=sample_empty,
    )

    rows = enrich(assets, profiles, last_bar_dates)
    frame = to_frame(rows)
    filtered = apply_static_filters(frame, canon=canon)
    save_universe(args.out, filtered)

    n_active = filtered.filter(filtered["alpaca_status"] == "active").height
    n_inactive = filtered.height - n_active
    elapsed = (datetime.now() - started).total_seconds()
    log.info(
        "build_universe.done",
        n_total=filtered.height,
        n_active=n_active,
        n_inactive=n_inactive,
        elapsed_s=round(elapsed, 1),
        note=(
            "Phase 2 GATE n_truly_delisted >= 500 is checked by "
            "scripts/verify_universe.py after sync_bars completes."
        ),
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(_amain(argv if argv is not None else sys.argv[1:]))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
