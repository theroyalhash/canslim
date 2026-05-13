"""Sync FMP fundamentals into per-endpoint parquet caches.

Endpoints synced (FMP Starter $29/mo verified):
  - /stable/income-statement (quarter, limit=40)   200 OK
  - /stable/income-statement (annual,  limit=10)   200 OK
  - /stable/key-metrics      (annual,  limit=10)   200 OK
  - /stable/ratios           (annual,  limit=10)   200 OK

NOT synced on Starter (`?period=quarter` returns 402 Premium Query
Parameter on key-metrics and ratios). When/if we upgrade the plan, the
quarter variants come back as separate FundamentalsEndpoint members.

Earnings-calendar stays out of scope. Bulk historical calendar already
lives in `data/earnings.py` (PR2); a per-symbol forward fetcher will
land alongside live order management in Phase 5.

Storage layout (see canslim.data.fundamentals_cache):
  data/fundamentals/income_quarter/{SYMBOL}.parquet
  data/fundamentals/income_annual/{SYMBOL}.parquet
  data/fundamentals/key_metrics_annual/{SYMBOL}.parquet
  data/fundamentals/ratios_annual/{SYMBOL}.parquet

Refresh: full-history fetch + union/dedup on
(symbol, period_end, period_type, accepted_date). Restatements preserved
as separate rows. See module docstring of `fundamentals_cache` for PIT
semantics.

Usage:
  python -m scripts.sync_fundamentals \\
      --symbols-file data/universe/symbols.txt \\
      --cache-dir data \\
      --concurrency 4 \\
      --progress-every 250
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import structlog

from canslim.data.fmp_client import FMPClient, FMPCredentials
from canslim.data.fundamentals_cache import (
    FundamentalsEndpoint,
    income_rows_to_frame,
    income_to_rows,
    metrics_rows_to_frame,
    metrics_to_rows,
    sync_endpoint_frame,
)
from scripts._bootstrap import (
    _log_progress,
    get_env_int,
    load_env,
    require_env,
)

log = structlog.get_logger(__name__)

ENDPOINT_QUARTER_LIMIT = 40
ENDPOINT_ANNUAL_LIMIT = 10


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Sync FMP fundamentals to per-endpoint parquet caches.")
    p.add_argument("--cache-dir", type=Path, default=Path("data"))
    p.add_argument("--symbols", type=str, default="")
    p.add_argument("--symbols-file", type=Path)
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument(
        "--progress-every",
        type=int,
        default=250,
        help="Emit progress log every N completed symbols (default: 250).",
    )
    return p.parse_args(argv)


def _resolve_symbols(args: argparse.Namespace) -> list[str]:
    if args.symbols_file:
        lines = args.symbols_file.read_text().splitlines()
        return [s.strip().upper() for s in lines if s.strip()]
    return [s.strip().upper() for s in args.symbols.split(",") if s.strip()]


# Endpoint plan: (FundamentalsEndpoint, async-fetcher-builder). The fetcher
# returns the parquet frame ready for sync_endpoint_frame. Keeping this as
# a list makes 402 graceful skip a single-task try/except instead of one
# giant function with four nested error blocks.
async def _fetch_income_quarter(
    client: FMPClient, symbol: str, fetched_at: datetime
) -> pl.DataFrame:
    data = await client.income_statement(symbol, period="quarter", limit=ENDPOINT_QUARTER_LIMIT)
    return income_rows_to_frame(
        income_to_rows(
            data,
            endpoint=FundamentalsEndpoint.INCOME_QUARTER,
            fetched_at=fetched_at,
        )
    )


async def _fetch_income_annual(
    client: FMPClient, symbol: str, fetched_at: datetime
) -> pl.DataFrame:
    data = await client.income_statement(symbol, period="annual", limit=ENDPOINT_ANNUAL_LIMIT)
    return income_rows_to_frame(
        income_to_rows(
            data,
            endpoint=FundamentalsEndpoint.INCOME_ANNUAL,
            fetched_at=fetched_at,
        )
    )


async def _fetch_key_metrics_annual(
    client: FMPClient, symbol: str, fetched_at: datetime
) -> pl.DataFrame:
    data = await client.key_metrics(symbol, period="annual", limit=ENDPOINT_ANNUAL_LIMIT)
    return metrics_rows_to_frame(
        metrics_to_rows(
            data,
            endpoint=FundamentalsEndpoint.KEY_METRICS_ANNUAL,
            fetched_at=fetched_at,
        )
    )


async def _fetch_ratios_annual(
    client: FMPClient, symbol: str, fetched_at: datetime
) -> pl.DataFrame:
    data = await client.ratios(symbol, period="annual", limit=ENDPOINT_ANNUAL_LIMIT)
    return metrics_rows_to_frame(
        metrics_to_rows(
            data,
            endpoint=FundamentalsEndpoint.RATIOS_ANNUAL,
            fetched_at=fetched_at,
        )
    )


EndpointFetcher = Callable[[FMPClient, str, datetime], Awaitable[pl.DataFrame]]
ENDPOINT_PLAN: tuple[tuple[FundamentalsEndpoint, EndpointFetcher], ...] = (
    (FundamentalsEndpoint.INCOME_QUARTER, _fetch_income_quarter),
    (FundamentalsEndpoint.INCOME_ANNUAL, _fetch_income_annual),
    (FundamentalsEndpoint.KEY_METRICS_ANNUAL, _fetch_key_metrics_annual),
    (FundamentalsEndpoint.RATIOS_ANNUAL, _fetch_ratios_annual),
)


async def _sync_one_endpoint(
    client: FMPClient,
    cache_dir: Path,
    symbol: str,
    fetched_at: datetime,
    endpoint: FundamentalsEndpoint,
    fetcher: EndpointFetcher,
) -> tuple[FundamentalsEndpoint, int, str | None]:
    """Fetch + merge a single endpoint for `symbol`. Captures any error so
    other endpoints of the same symbol continue (e.g. quarter key-metrics
    returns 402 on Starter but income endpoints still need to land)."""
    try:
        frame = await fetcher(client, symbol, fetched_at)
        _, _, n_added = sync_endpoint_frame(cache_dir, endpoint, symbol, frame)
        return endpoint, n_added, None
    except Exception as e:
        return endpoint, 0, f"{type(e).__name__}: {e}"


async def _sync_one_symbol(
    client: FMPClient,
    cache_dir: Path,
    symbol: str,
    fetched_at: datetime,
) -> tuple[str, dict[str, int], dict[str, str]]:
    """Sync all endpoints for `symbol` independently and aggregate results."""
    added: dict[str, int] = {}
    errors: dict[str, str] = {}
    for endpoint, fetcher in ENDPOINT_PLAN:
        ep, n_added, err = await _sync_one_endpoint(
            client, cache_dir, symbol, fetched_at, endpoint, fetcher
        )
        if err is not None:
            errors[ep.value] = err
        else:
            added[ep.value] = n_added
    return symbol, added, errors


async def _amain(argv: list[str]) -> int:
    args = _parse_args(argv)
    load_env()

    fmp_key = require_env("FMP_API_KEY")
    fmp_rate = get_env_int("FMP_RATE_PER_SEC", default=4)
    fmp_burst = get_env_int("FMP_BURST", default=8)

    symbols = _resolve_symbols(args)
    if not symbols:
        log.error("sync_fundamentals.no_symbols")
        return 2

    log.info(
        "sync_fundamentals.start",
        n_symbols=len(symbols),
        cache_dir=str(args.cache_dir),
        fmp_rate_per_sec=fmp_rate,
        fmp_burst=fmp_burst,
        concurrency=args.concurrency,
        progress_every=args.progress_every,
        endpoints=[e.value for e, _ in ENDPOINT_PLAN],
    )

    creds = FMPCredentials(api_key=fmp_key)
    fetched_at = datetime.now(tz=UTC)
    started = time.monotonic()

    n_symbols_fully_ok = 0
    n_symbols_partial = 0
    n_symbols_fully_failed = 0
    total_added = 0
    endpoint_errors: dict[str, int] = {e.value: 0 for e, _ in ENDPOINT_PLAN}
    n_done = 0
    total = len(symbols)

    async with FMPClient(
        creds,
        max_concurrent=args.concurrency,
        rate_per_sec=fmp_rate,
        burst=fmp_burst,
    ) as client:
        tasks = [_sync_one_symbol(client, args.cache_dir, s, fetched_at) for s in symbols]
        for fut in asyncio.as_completed(tasks):
            sym, added, errors = await fut
            n_done += 1
            if added and not errors:
                n_symbols_fully_ok += 1
            elif added and errors:
                n_symbols_partial += 1
                for ep_name, err in errors.items():
                    endpoint_errors[ep_name] += 1
                    log.warning(
                        "sync_fundamentals.endpoint_error",
                        symbol=sym,
                        endpoint=ep_name,
                        err=err,
                    )
            else:
                n_symbols_fully_failed += 1
                for ep_name, err in errors.items():
                    endpoint_errors[ep_name] += 1
                    log.warning(
                        "sync_fundamentals.endpoint_error",
                        symbol=sym,
                        endpoint=ep_name,
                        err=err,
                    )
            total_added += sum(added.values())
            if n_done % args.progress_every == 0:
                _log_progress(
                    "sync_fundamentals.progress",
                    n_done=n_done,
                    n_total=total,
                    n_err=n_symbols_fully_failed,
                    started_monotonic=started,
                )

    elapsed = time.monotonic() - started
    log.info(
        "sync_fundamentals.done",
        n_symbols_fully_ok=n_symbols_fully_ok,
        n_symbols_partial=n_symbols_partial,
        n_symbols_fully_failed=n_symbols_fully_failed,
        endpoint_error_counts=endpoint_errors,
        total_rows_added=total_added,
        elapsed_s=round(elapsed, 1),
    )
    return 0 if n_symbols_fully_failed == 0 else 1


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(_amain(argv if argv is not None else sys.argv[1:]))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
