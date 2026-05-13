"""Sync FMP fundamentals into per-endpoint parquet caches.

Endpoints synced (PR12 scope):
  - /stable/income-statement (quarter, limit=40)
  - /stable/income-statement (annual, limit=10)
  - /stable/key-metrics      (quarter, limit=40)
  - /stable/ratios           (quarter, limit=40)

Earnings-calendar is intentionally out of PR12. Bulk historical calendar
already lives in `data/earnings.py` (PR2); a per-symbol forward fetcher
will land alongside live order management in Phase 5.

Storage layout (per-endpoint, see canslim.data.fundamentals_cache):
  data/fundamentals/income_quarter/{SYMBOL}.parquet
  data/fundamentals/income_annual/{SYMBOL}.parquet
  data/fundamentals/key_metrics_quarter/{SYMBOL}.parquet
  data/fundamentals/ratios_quarter/{SYMBOL}.parquet

Refresh: full-history fetch + union/dedup on
(symbol, period_end, period_type, accepted_date). Restatements preserved
as separate rows. See module docstring of `fundamentals_cache` for the
PIT semantics.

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
from datetime import UTC, datetime
from pathlib import Path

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


async def _sync_one_symbol(
    client: FMPClient,
    cache_dir: Path,
    symbol: str,
    fetched_at: datetime,
) -> tuple[str, dict[str, int], str | None]:
    """Fetch the four endpoints for `symbol` and merge them into the cache.

    Returns `(symbol, {endpoint: n_added}, error_str_or_None)`. Wrapped in
    try/except so a single-symbol failure does not kill the gather pool
    (same pattern as sync_bars._sync_one_isolated).
    """
    try:
        added: dict[str, int] = {}

        # 1) income-statement quarter
        q_income = await client.income_statement(
            symbol, period="quarter", limit=ENDPOINT_QUARTER_LIMIT
        )
        rows = income_to_rows(
            q_income,
            endpoint=FundamentalsEndpoint.INCOME_QUARTER,
            fetched_at=fetched_at,
        )
        _, _, n_added = sync_endpoint_frame(
            cache_dir,
            FundamentalsEndpoint.INCOME_QUARTER,
            symbol,
            income_rows_to_frame(rows),
        )
        added[FundamentalsEndpoint.INCOME_QUARTER.value] = n_added

        # 2) income-statement annual
        a_income = await client.income_statement(
            symbol, period="annual", limit=ENDPOINT_ANNUAL_LIMIT
        )
        rows = income_to_rows(
            a_income,
            endpoint=FundamentalsEndpoint.INCOME_ANNUAL,
            fetched_at=fetched_at,
        )
        _, _, n_added = sync_endpoint_frame(
            cache_dir,
            FundamentalsEndpoint.INCOME_ANNUAL,
            symbol,
            income_rows_to_frame(rows),
        )
        added[FundamentalsEndpoint.INCOME_ANNUAL.value] = n_added

        # 3) key-metrics quarter
        q_metrics = await client.key_metrics(symbol, period="quarter", limit=ENDPOINT_QUARTER_LIMIT)
        mrows = metrics_to_rows(
            q_metrics,
            endpoint=FundamentalsEndpoint.KEY_METRICS_QUARTER,
            fetched_at=fetched_at,
        )
        _, _, n_added = sync_endpoint_frame(
            cache_dir,
            FundamentalsEndpoint.KEY_METRICS_QUARTER,
            symbol,
            metrics_rows_to_frame(mrows),
        )
        added[FundamentalsEndpoint.KEY_METRICS_QUARTER.value] = n_added

        # 4) ratios quarter
        q_ratios = await client.ratios(symbol, period="quarter", limit=ENDPOINT_QUARTER_LIMIT)
        rrows = metrics_to_rows(
            q_ratios,
            endpoint=FundamentalsEndpoint.RATIOS_QUARTER,
            fetched_at=fetched_at,
        )
        _, _, n_added = sync_endpoint_frame(
            cache_dir,
            FundamentalsEndpoint.RATIOS_QUARTER,
            symbol,
            metrics_rows_to_frame(rrows),
        )
        added[FundamentalsEndpoint.RATIOS_QUARTER.value] = n_added

        return symbol, added, None
    except Exception as e:  # we isolate per-symbol failures
        return symbol, {}, f"{type(e).__name__}: {e}"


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
    )

    creds = FMPCredentials(api_key=fmp_key)
    fetched_at = datetime.now(tz=UTC)
    started = time.monotonic()

    total_added = 0
    n_ok = 0
    n_err = 0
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
            sym, added, err = await fut
            n_done += 1
            if err is not None:
                n_err += 1
                log.warning("sync_fundamentals.error", symbol=sym, err=err)
            else:
                n_ok += 1
                total_added += sum(added.values())
            if n_done % args.progress_every == 0:
                _log_progress(
                    "sync_fundamentals.progress",
                    n_done=n_done,
                    n_total=total,
                    n_err=n_err,
                    started_monotonic=started,
                )

    elapsed = time.monotonic() - started
    log.info(
        "sync_fundamentals.done",
        n_ok=n_ok,
        n_err=n_err,
        total_rows_added=total_added,
        elapsed_s=round(elapsed, 1),
    )
    return 0 if n_err == 0 else 1


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(_amain(argv if argv is not None else sys.argv[1:]))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
