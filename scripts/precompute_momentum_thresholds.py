"""Precompute the cross-sectional p90 momentum threshold (Issue #47).

Reads every per-symbol features parquet under ``<cache_dir>/features``,
groups by ``bar_date``, and emits the 90th-percentile of ``mom_12_1``
across the universe per bar to
``<cache_dir>/features/_momentum_p90.parquet``.

The output file is consumed by the ``momentum`` strategy variant
(``canslim.strategy.variants.momentum.MomentumStrategy``) at runtime.

This script is **one-shot** — it overwrites the output parquet whole.
It is safe to re-run after ``scripts/precompute_features.py`` updates
the per-symbol features cache.

The leading underscore in ``_momentum_p90.parquet`` keeps the file out
of the per-symbol features producer glob, so the producers do not
self-pollute on re-run.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from canslim.backtest.features_cache import FEATURES_DIRNAME  # noqa: E402
from canslim.backtest.momentum_thresholds import (  # noqa: E402
    build_p90_thresholds,
    p90_path,
    write_p90_thresholds,
)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Precompute the cross-sectional p90 momentum threshold for the "
            "Pure Momentum strategy variant."
        ),
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        required=True,
        help="Root cache directory (the one that holds bars/, features/, ...).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    features_dir = args.cache_dir / FEATURES_DIRNAME
    if not features_dir.is_dir():
        print(
            f"[precompute_momentum_thresholds] features dir not found: {features_dir}",
            file=sys.stderr,
        )
        return 1

    frame = build_p90_thresholds(features_dir)
    out_path = p90_path(args.cache_dir)
    if frame.is_empty():
        print(
            f"[precompute_momentum_thresholds] no eligible features parquets in {features_dir}; "
            "writing empty schema frame.",
            file=sys.stderr,
        )
    write_p90_thresholds(args.cache_dir, frame)
    print(f"[precompute_momentum_thresholds] wrote {frame.height} thresholds to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
