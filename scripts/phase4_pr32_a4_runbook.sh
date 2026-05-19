#!/usr/bin/env bash
# ============================================================================
# Phase 4 PR32b — A4 kitchen-sink ACCEPTANCE runbook (Armed Setup Watchdog)
# ============================================================================
# Purpose: validate that PR32b (Armed Setup Watchdog) unlocks N-gate trades.
# Baseline (PR31, A4 same overrides): 0 trades, 74882 fail_gates, N=10.3%.
# Expected with PR32b: armed_new > 0, fired_armed > 0, real trades materialize.
#
# DoD #6 (owner-side, NOT a PR32b blocker):
#   PASS: n_trades_OOS >= 50 AND n_trades_total >= 200
#   FAIL: open PR32c with diagnostic — DO NOT revert PR32b
#
# Locked windows (Variant B):
#   IS       2020-01-01 -> 2024-06-30
#   Embargo  2024-07-01 -> 2024-07-31
#   OOS      2024-08-01 -> 2025-12-31
#   Holdout  2026-01-01 -> 2026-05-11
# CLI quirk: --holdout-end must be <= --oos-end.
# Workaround: pass --oos-end 2026-05-11 (encompasses holdout, single window).
#
# Run on VPS from ~/canslim. Wall-clock ~1-2h (Hetzner/AWS, 5662 bundles).
# ============================================================================

set -euo pipefail
cd ~/canslim

RUN_DIR="runs/phase4_pr32_a4"
REPORT="${RUN_DIR}/report.md"
STDOUT="${RUN_DIR}/stdout.txt"

# ----------------------------------------------------------------------------
# 0. Preflight — confirm we are on the merged PR32b main
# ----------------------------------------------------------------------------
echo "=========================================="
echo "0. PREFLIGHT"
echo "=========================================="

git fetch origin main
git checkout main
git pull --ff-only

HEAD_SHA=$(git rev-parse HEAD)
EXPECTED="344aaedc847ab632acb81fd61bc9a07a1858e40c"
echo "HEAD:     ${HEAD_SHA}"
echo "Expected: ${EXPECTED}"
if [[ "${HEAD_SHA}" != "${EXPECTED}" ]]; then
  echo "WARN: HEAD does not match expected PR32b merge sha."
  echo "Proceeding anyway — main may have advanced. Verify manually."
fi

# Confirm armed_setups.py exists (PR32b artifact)
if [[ ! -f src/canslim/backtest/armed_setups.py ]]; then
  echo "FATAL: src/canslim/backtest/armed_setups.py not found. PR32b not on this checkout."
  exit 1
fi

# Confirm A4 override is on disk (left over from prior phase4_a4 run)
OVERRIDE="config/experiments/a4_kitchen_sink.yaml"
if [[ ! -f "${OVERRIDE}" ]]; then
  echo "FATAL: ${OVERRIDE} missing. Restore from prior phase4_a4_runbook.sh."
  exit 1
fi
echo ""
echo "A4 override in effect:"
cat "${OVERRIDE}"

# ----------------------------------------------------------------------------
# 1. Sync deps
# ----------------------------------------------------------------------------
echo ""
echo "=========================================="
echo "1. SYNC DEPS (uv)"
echo "=========================================="
make ci-deps

# Sanity: armed_setups module imports
.venv/bin/python -c "from canslim.backtest.armed_setups import ArmedSetup, arm_new_setups; print('armed_setups import OK')"

# ----------------------------------------------------------------------------
# 2. Run A4 backtest with PR32b engine
# ----------------------------------------------------------------------------
echo ""
echo "=========================================="
echo "2. RUN BACKTEST (background, ~1-2h)"
echo "=========================================="

mkdir -p "${RUN_DIR}"

nohup env CANSLIM_OVERRIDES="${OVERRIDE}" \
  .venv/bin/python -m scripts.run_backtest \
    --cache-dir data \
    --universe data/universe/symbols_phase4.txt \
    --is-start 2020-01-01 --is-end 2024-06-30 \
    --embargo-start 2024-07-01 --embargo-end 2024-07-31 \
    --oos-start 2024-08-01 --oos-end 2026-05-11 \
    --starting-equity 100000 \
    --progress-every 50 \
    --report-out "${REPORT}" \
    > "${STDOUT}" 2>&1 &

PID=$!
echo "${PID}" > "${RUN_DIR}/pid"
echo "PID:    ${PID}"
echo "Log:    ${STDOUT}"
echo "Report: ${REPORT}"
echo ""
echo "Monitor:"
echo "  tail -f ${STDOUT}"
echo "  grep '\\[progress\\]' ${STDOUT} | tail"
echo ""
echo "Wait for completion, then run section 3 manually:"
echo "  bash ${0} verify"

# ----------------------------------------------------------------------------
# 3. Verification (run after backtest finishes)
# ----------------------------------------------------------------------------
if [[ "${1:-}" == "verify" ]]; then
  echo ""
  echo "=========================================="
  echo "3. VERIFY OUTPUT"
  echo "=========================================="

  if [[ ! -f "${REPORT}" ]]; then
    echo "FATAL: ${REPORT} not produced. Check ${STDOUT}."
    exit 1
  fi

  echo ""
  echo "--- scan_funnel_summary lines ---"
  grep -E "scan_funnel_summary" "${REPORT}" || echo "(none — investigate)"

  echo ""
  echo "--- n_trades / Calmar / GATE ---"
  grep -E "n_trades_(IS|OOS|total)|Calmar|GATE" "${REPORT}" || true

  echo ""
  echo "--- armed_* aggregates (PR32b new fields) ---"
  grep -oE "armed_new=[0-9]+|fired_armed=[0-9]+|expired_armed=[0-9]+|invalidated_armed=[0-9]+" "${REPORT}" \
    | sort | uniq -c | sort -rn | head -40 || true

  echo ""
  echo "--- PASS/FAIL determination ---"
  N_OOS=$(grep -oE "n_trades_OOS[= ]*[0-9]+" "${REPORT}" | head -1 | grep -oE "[0-9]+$" || echo "0")
  N_TOTAL=$(grep -oE "n_trades_total[= ]*[0-9]+" "${REPORT}" | head -1 | grep -oE "[0-9]+$" || echo "0")
  echo "n_trades_OOS:   ${N_OOS}  (gate >= 50)"
  echo "n_trades_total: ${N_TOTAL}  (gate >= 200)"

  if (( N_OOS >= 50 )) && (( N_TOTAL >= 200 )); then
    echo ""
    echo "RESULT: PASS — Phase 4.x milestone closed. Plan next phase."
  else
    echo ""
    echo "RESULT: FAIL — open PR32c with diagnostic. DO NOT revert PR32b."
    echo "Diagnostic data to attach:"
    echo "  - ${REPORT}"
    echo "  - armed_* aggregate counts above"
    echo "  - funnel_diff.md (PR31 baseline vs PR32 totals)"
  fi
fi

echo ""
echo "=========================================="
echo "Runbook complete. Send back to owner:"
echo "  - ${REPORT}"
echo "  - ${STDOUT} (compressed if big)"
echo "  - funnel_diff.md (filled-in template)"
echo "=========================================="
