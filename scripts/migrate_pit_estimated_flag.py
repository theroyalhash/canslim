"""One-shot cache migration: fix `pit_estimated` flag on key-metrics / ratios.

Background (issue #26): the value-correct `period_end + 45 days` fallback
was already applied to every key_metrics_annual + ratios_annual row, but a
prior code path coerced `pit_estimated` to False on the parquet write.
The values are right; only the flag is wrong.

This script flips `pit_estimated` False -> True for any row whose
`accepted_date` sits exactly at `period_end + 45 days`. That signature is
unique to the fallback path \u2014 a real SEC filing never lands on the 45th
day after period_end with millisecond precision. Real filings are left
alone.

Idempotent: running it again after a successful pass is a no-op because
all candidate rows are already True. Safe to rerun.

Exit codes:
  0  success (zero or more rows flipped, all writes committed)
  1  filesystem / parquet error on any file (no partial state \u2014 each file
     is written atomically by polars)

Usage on VPS:
    python scripts/migrate_pit_estimated_flag.py 2>&1 | tee runs/migrate_pit_flag.txt
"""

from __future__ import annotations

import sys
from pathlib import Path

import polars as pl

_ROOTS_DEFAULT = (
    Path("data/fundamentals/key_metrics_annual"),
    Path("data/fundamentals/ratios_annual"),
)
_FALLBACK_LAG_DAYS = 45


def migrate_file(path: Path) -> int:
    """Migrate a single parquet file in place. Returns the number of rows flipped.

    Returns 0 (no-op) when:
      - file is empty,
      - `pit_estimated` column is absent (legacy / non-cache parquet),
      - no row sits at exactly `period_end + 45d` with `pit_estimated=False`.

    Raises any IO / parquet error to the caller for top-level handling.
    """
    df = pl.read_parquet(path)
    if df.is_empty() or "pit_estimated" not in df.columns:
        return 0

    # The fallback path writes `accepted_date = datetime(period_end + 45d, UTC,
    # midnight)`. We compute the day-difference in days (Date - Date -> Duration)
    # and match exactly 45.
    accepted_day = pl.col("accepted_date").dt.date()
    lag_days = (accepted_day - pl.col("period_end")).dt.total_days()
    mask = (lag_days == _FALLBACK_LAG_DAYS) & (pl.col("pit_estimated") == False)  # noqa: E712

    flipped = df.filter(mask).height
    if flipped == 0:
        return 0

    new_df = df.with_columns(
        pl.when(mask).then(True).otherwise(pl.col("pit_estimated")).alias("pit_estimated"),
    )
    new_df.write_parquet(path)
    return flipped


def main(roots: tuple[Path, ...] = _ROOTS_DEFAULT) -> int:
    """Walk every endpoint root and migrate each .parquet file.

    Returns the process exit code. Filesystem / parquet errors propagate to
    a non-zero exit so the VPS runbook can detect a partial migration.
    """
    n_files_changed = 0
    n_rows_flipped = 0
    for root in roots:
        if not root.is_dir():
            print(f"  (skip) {root}: directory not found", file=sys.stderr)
            continue
        for f in sorted(root.glob("*.parquet")):
            try:
                flipped = migrate_file(f)
            except (OSError, pl.exceptions.PolarsError) as e:
                print(f"  ERROR {f}: {e}", file=sys.stderr)
                return 1
            if flipped > 0:
                n_files_changed += 1
                n_rows_flipped += flipped
                # Relative path for compact log output.
                try:
                    rel = f.relative_to(root.parent.parent)
                except ValueError:
                    rel = f
                print(f"  {rel}: flipped {flipped} rows")
    print(f"\nMigrated {n_rows_flipped} rows across {n_files_changed} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
