"""Build the survivorship-free universe parquet from Alpaca + FMP.

Usage:
  python -m scripts.build_universe --out data/universe/universe.parquet

Steps:
  1. Pull active + inactive assets from Alpaca.
  2. Filter to canon exchanges + asset_class.
  3. For each inactive asset, look up last bar date from local cache
     (run `sync_bars` first for inactive symbols).
  4. Pull /stable/profile from FMP for each surviving candidate.
  5. Apply canon.universe static filters.
  6. Persist parquet.

Reads credentials from env: ALPACA_API_KEY, ALPACA_SECRET_KEY, FMP_API_KEY.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime
from pathlib import Path

import structlog

from canslim.config import load_canon
from canslim.data.alpaca_client import AlpacaClient, AlpacaCredentials
from canslim.data.bars import last_cached_date
from canslim.data.fmp_client import CompanyProfile, FMPClient, FMPCredentials
from canslim.universe.builder import (
    apply_static_filters,
    enrich,
    save_universe,
    to_frame,
)

log = structlog.get_logger(__name__)

# Phase 2 GATE per SPEC: universe must contain >= 500 delisted (inactive)
# tickers from 2015-2024 to be considered survivorship-free.
PHASE2_MIN_INACTIVE_TICKERS = 500


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Build canslim survivorship-free universe.")
    p.add_argument("--out", type=Path, default=Path("data/universe/universe.parquet"))
    p.add_argument("--cache-dir", type=Path, default=Path("data"))
    p.add_argument("--fmp-concurrency", type=int, default=4)
    return p.parse_args(argv)


async def _amain(argv: list[str]) -> int:
    args = _parse_args(argv)

    api_key = os.environ.get("ALPACA_API_KEY")
    secret = os.environ.get("ALPACA_SECRET_KEY")
    fmp_key = os.environ.get("FMP_API_KEY")
    if not api_key or not secret or not fmp_key:
        log.error("missing env vars ALPACA_API_KEY / ALPACA_SECRET_KEY / FMP_API_KEY")
        return 2

    canon = load_canon()
    log.info("build_universe.start", out=str(args.out))
    started = datetime.now()

    alpaca_creds = AlpacaCredentials(api_key=api_key, secret_key=secret)
    fmp_creds = FMPCredentials(api_key=fmp_key)

    async with AlpacaClient(alpaca_creds) as alpaca:
        assets = await alpaca.list_all_assets()
    log.info("build_universe.assets", n_total=len(assets))

    # Last cached bar date per symbol (used for survivorship-free PIT later).
    last_bar_dates = {a.symbol: last_cached_date(args.cache_dir, a.symbol) for a in assets}

    # Pre-filter by exchange + asset_class to avoid burning FMP credits on junk.
    pre_keep = {
        a.symbol
        for a in assets
        if a.exchange.upper() in {x.upper() for x in canon["universe"]["exchanges"]}
        and a.asset_class == "us_equity"
    }
    assets = [a for a in assets if a.symbol in pre_keep]
    log.info("build_universe.assets_pre_filtered", n_kept=len(assets))

    # Pull FMP profiles with bounded concurrency.
    sem = asyncio.Semaphore(args.fmp_concurrency)
    profiles: dict[str, CompanyProfile] = {}

    async def _fetch_profile(client: FMPClient, sym: str) -> tuple[str, CompanyProfile | None]:
        async with sem:
            return sym, await client.profile(sym)

    async with FMPClient(fmp_creds, max_concurrent=args.fmp_concurrency) as fmp:
        tasks = [_fetch_profile(fmp, a.symbol) for a in assets]
        for fut in asyncio.as_completed(tasks):
            sym, prof = await fut
            if prof is not None:
                profiles[sym] = prof
    log.info("build_universe.profiles", n_profiles=len(profiles))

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
    )
    if n_inactive < PHASE2_MIN_INACTIVE_TICKERS:
        log.warning(
            "build_universe.gate_warning",
            msg="Phase 2 GATE expects >= 500 inactive (delisted) tickers",
            n_inactive=n_inactive,
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(_amain(argv if argv is not None else sys.argv[1:]))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
