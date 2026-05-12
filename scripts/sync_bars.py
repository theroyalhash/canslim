"""Bootstrap / incrementally sync the bars parquet cache for a list of symbols.

Usage:
  python -m scripts.sync_bars --start 2015-01-01 --end 2026-05-01 --symbols AAPL,MSFT
  python -m scripts.sync_bars --start 2015-01-01 --symbols-file data/universe/symbols.txt

Reads credentials from env: ALPACA_API_KEY, ALPACA_SECRET_KEY.
Writes parquet to: <repo>/data/bars/{SYMBOL}.parquet (configurable).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import structlog

from canslim.data.alpaca_client import AlpacaClient, AlpacaCredentials
from canslim.data.bars import (
    bars_to_frame,
    last_cached_date,
    load_bars,
    merge_bars,
    write_bars,
)

log = structlog.get_logger(__name__)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Sync Alpaca daily bars to local cache.")
    p.add_argument("--start", type=date.fromisoformat, default=date(2015, 1, 1))
    p.add_argument("--end", type=date.fromisoformat, default=date.today())
    p.add_argument("--cache-dir", type=Path, default=Path("data"))
    p.add_argument("--symbols", type=str, default="")
    p.add_argument("--symbols-file", type=Path)
    p.add_argument("--concurrency", type=int, default=8)
    return p.parse_args(argv)


def _resolve_symbols(args: argparse.Namespace) -> list[str]:
    if args.symbols_file:
        lines = args.symbols_file.read_text().splitlines()
        return [s.strip().upper() for s in lines if s.strip()]
    return [s.strip().upper() for s in args.symbols.split(",") if s.strip()]


async def _sync_one(
    client: AlpacaClient,
    cache_dir: Path,
    symbol: str,
    *,
    start: date,
    end: date,
) -> tuple[str, int]:
    cached = last_cached_date(cache_dir, symbol)
    fetch_start = (cached + timedelta(days=1)) if cached else start
    if fetch_start > end:
        return symbol, 0
    new_bars = await client.get_daily_bars(symbol, start=fetch_start, end=end, adjustment="split")
    if not new_bars:
        return symbol, 0
    new_frame = bars_to_frame(new_bars)
    existing = load_bars(cache_dir, symbol)
    merged = merge_bars(existing, new_frame)
    write_bars(cache_dir, symbol, merged)
    return symbol, len(new_bars)


async def _amain(argv: list[str]) -> int:
    args = _parse_args(argv)
    symbols = _resolve_symbols(args)
    if not symbols:
        log.error("no symbols provided; pass --symbols or --symbols-file")
        return 2

    api_key = os.environ.get("ALPACA_API_KEY")
    secret = os.environ.get("ALPACA_SECRET_KEY")
    if not api_key or not secret:
        log.error("missing env vars ALPACA_API_KEY / ALPACA_SECRET_KEY")
        return 2

    creds = AlpacaCredentials(api_key=api_key, secret_key=secret)
    log.info(
        "sync_bars.start",
        n_symbols=len(symbols),
        start=args.start.isoformat(),
        end=args.end.isoformat(),
        cache_dir=str(args.cache_dir),
    )

    started = datetime.now()
    async with AlpacaClient(creds, max_concurrent=args.concurrency) as client:
        results = await asyncio.gather(
            *(
                _sync_one(client, args.cache_dir, s, start=args.start, end=args.end)
                for s in symbols
            ),
            return_exceptions=True,
        )

    n_ok, n_err, total_new = 0, 0, 0
    for r in results:
        if isinstance(r, BaseException):
            n_err += 1
            log.warning("sync_bars.error", err=str(r))
            continue
        n_ok += 1
        total_new += r[1]
    elapsed = (datetime.now() - started).total_seconds()
    log.info(
        "sync_bars.done",
        n_ok=n_ok,
        n_err=n_err,
        total_new_bars=total_new,
        elapsed_s=round(elapsed, 1),
    )
    return 0 if n_err == 0 else 1


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(_amain(argv if argv is not None else sys.argv[1:]))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
