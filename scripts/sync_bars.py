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
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import structlog

from canslim.data.alpaca_client import (
    DATA_FEED_DEFAULT,
    DATA_FEED_IEX,
    DATA_FEED_SIP,
    TRADING_BASE_DEFAULT,
    AlpacaClient,
    AlpacaCredentials,
    DataFeed,
)
from canslim.data.bars import (
    bars_to_frame,
    last_cached_date,
    load_bars,
    merge_bars,
    write_bars,
)
from scripts._bootstrap import _log_progress, get_env_str, load_env, require_env

log = structlog.get_logger(__name__)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Sync Alpaca daily bars to local cache.")
    p.add_argument("--start", type=date.fromisoformat, default=date(2015, 1, 1))
    p.add_argument("--end", type=date.fromisoformat, default=date.today())
    p.add_argument("--cache-dir", type=Path, default=Path("data"))
    p.add_argument("--symbols", type=str, default="")
    p.add_argument("--symbols-file", type=Path)
    p.add_argument("--concurrency", type=int, default=8)
    p.add_argument(
        "--progress-every",
        type=int,
        default=500,
        help="Emit progress log every N completed symbols (default: 500).",
    )
    return p.parse_args(argv)


def _resolve_data_feed() -> DataFeed:
    """Resolve ALPACA_DATA_FEED env to a DataFeed literal."""
    raw = get_env_str("ALPACA_DATA_FEED", default=DATA_FEED_DEFAULT).strip().lower()
    if raw == DATA_FEED_SIP:
        return DATA_FEED_SIP
    if raw == DATA_FEED_IEX:
        return DATA_FEED_IEX
    raise ValueError(f"ALPACA_DATA_FEED must be 'sip' or 'iex', got {raw!r}")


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


async def _sync_one_isolated(
    client: AlpacaClient,
    cache_dir: Path,
    symbol: str,
    *,
    start: date,
    end: date,
) -> tuple[str, int, str | None]:
    """Wrap `_sync_one` so a single failure does not kill the pool."""
    try:
        sym, n = await _sync_one(client, cache_dir, symbol, start=start, end=end)
        return sym, n, None
    except Exception as e:
        return symbol, 0, f"{type(e).__name__}: {e}"


async def _amain(argv: list[str]) -> int:
    args = _parse_args(argv)
    load_env()
    symbols = _resolve_symbols(args)
    if not symbols:
        log.error("no symbols provided; pass --symbols or --symbols-file")
        return 2

    api_key = require_env("ALPACA_API_KEY")
    secret = require_env("ALPACA_SECRET_KEY")
    trading_base = get_env_str("ALPACA_TRADING_BASE", default=TRADING_BASE_DEFAULT)
    data_feed = _resolve_data_feed()

    creds = AlpacaCredentials(
        api_key=api_key,
        secret_key=secret,
        trading_base=trading_base,
        data_feed=data_feed,
    )
    log.info(
        "sync_bars.start",
        n_symbols=len(symbols),
        start=args.start.isoformat(),
        end=args.end.isoformat(),
        cache_dir=str(args.cache_dir),
        alpaca_endpoint=trading_base,
        data_feed=data_feed,
        progress_every=args.progress_every,
    )
    if data_feed == DATA_FEED_SIP and args.end >= date.today():
        log.warning(
            "sync_bars.feed_advisory",
            note=(
                "SIP feed on the free Alpaca tier returns 403 for T-0/T-1. "
                "Set ALPACA_DATA_FEED=iex or move --end back one day if you "
                "hit 403s."
            ),
        )

    started = time.monotonic()
    n_ok = 0
    n_err = 0
    total_new = 0
    n_done = 0
    total = len(symbols)
    async with AlpacaClient(creds, max_concurrent=args.concurrency) as client:
        tasks = [
            _sync_one_isolated(client, args.cache_dir, s, start=args.start, end=args.end)
            for s in symbols
        ]
        for fut in asyncio.as_completed(tasks):
            sym, n, err = await fut
            n_done += 1
            if err is not None:
                n_err += 1
                log.warning("sync_bars.error", symbol=sym, err=err)
            else:
                n_ok += 1
                total_new += n
            if n_done % args.progress_every == 0:
                _log_progress("sync_bars.progress", n_done, total, n_err, started)

    elapsed = time.monotonic() - started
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
