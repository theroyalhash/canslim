#!/usr/bin/env python3
"""build_delisted_universe.py — validate + append post-2021 US delisted symbols.

Stages:
  1. VALIDATE — FMP profile per seed symbol:
       isActivelyTrading=False, exchange in US, extract metadata
  2. BARS CHECK — quick probe: does FMP have price bars in 2021-2024?
  3. APPEND — merge validated into universe.parquet (idempotent, skip existing)

Writes:
  data/universe/delisted_validated.csv   — full validation report
  data/universe/universe.parquet         — updated (appended) in-place

Run:
    cd ~/canslim && source .venv/bin/activate
    set -a && source .env && set +a
    python -m scripts.build_delisted_universe 2>&1 | tee runs/build_delisted_universe.txt
"""

from __future__ import annotations

import csv
import json
import os
import sys
import time
import urllib.request
from datetime import date
from pathlib import Path

import polars as pl

FMP_KEY  = os.getenv("FMP_API_KEY", "")
BASE     = "https://financialmodelingprep.com/stable"
SLEEP_S  = 0.25   # 4 req/s

UNIVERSE_PATH = Path("data/universe/universe.parquet")
OUT_CSV       = Path("data/universe/delisted_validated.csv")

US_EXCHANGES = {"NYSE", "NASDAQ", "AMEX", "OTC", "ARCA", "BATS", "NYSEAM", "NYSEARCA"}

# ---------------------------------------------------------------------------
# Curated seed list: symbol -> (description, category)
# Focused on large-cap names likely to have passed CAN SLIM screening at peak.
# Validation step will filter out anything with missing data or wrong status.
# ---------------------------------------------------------------------------
SEED = {
    # ── Bank failures 2023 (highest priority: appeared healthy, then sudden collapse) ──
    "SIVB":  ("SVB Financial Group",          "bank_failure"),
    "FRC":   ("First Republic Bank",          "bank_failure"),
    "SBNY":  ("Signature Bank",               "bank_failure"),
    "SI":    ("Silvergate Capital",            "bank_failure"),

    # ── Major M&A targets 2021-2024 (would have been CAN SLIM momentum picks) ──
    "ATVI":  ("Activision Blizzard",          "ma_msft_2024"),
    "VMW":   ("VMware",                       "ma_avgo_2023"),
    "TWTR":  ("Twitter",                      "ma_musk_2022"),
    "XLNX":  ("Xilinx",                       "ma_amd_2022"),
    "CERN":  ("Cerner",                       "ma_orcl_2022"),
    "HZNP":  ("Horizon Therapeutics",         "ma_amgn_2023"),
    "MXIM":  ("Maxim Integrated",             "ma_adi_2021"),
    "KSU":   ("Kansas City Southern",         "ma_cp_2021"),
    "CTXS":  ("Citrix Systems",               "ma_private_2022"),
    "ZEN":   ("Zendesk",                      "ma_private_2022"),
    "CLDR":  ("Cloudera",                     "ma_private_2021"),
    "PBCT":  ("People's United Financial",    "ma_mtb_2022"),
    "WORK":  ("Slack Technologies",           "ma_crm_2021"),
    "INFO":  ("IHS Markit",                   "ma_spgi_2022"),
    "RDFN":  ("Redfin",                       "ma_rkt_2024"),
    "LHCG":  ("LHC Group",                    "ma_unh_2023"),
    "IAA":   ("IAA Inc",                      "ma_rba_2023"),
    "FORG":  ("ForgeRock",                    "ma_ping_2023"),
    "PING":  ("Ping Identity",                "ma_thales_2023"),
    "NLOK":  ("NortonLifeLock",               "ma_gen_2022"),
    "MIME":  ("Mimecast",                     "ma_private_2022"),
    "FMFC":  ("First Midwest Bancorp",        "ma_onb_2022"),
    "GLOG":  ("GasLog",                       "ma_private_2021"),
    "WIFI":  ("Boingo Wireless",              "ma_private_2022"),
    "LHCG":  ("LHC Group",                    "ma_unh_2023"),
    "COUP":  ("Coupa Software",               "ma_private_2023"),
    "PNFP":  ("Pinnacle Financial",           "check_active"),  # might still be active
    "PCTY":  ("Paylocity",                    "check_active"),  # might still be active
    "QDEL":  ("QuidelOrtho",                  "check_active"),  # might still be active

    # ── Bankruptcies 2021-2023 (went to zero) ──
    "RIDE":  ("Lordstown Motors",             "bankruptcy_2023"),
    "SRNE":  ("Sorrento Therapeutics",        "bankruptcy_2023"),
    "FTCH":  ("Farfetch",                     "bankruptcy_2024"),
    "BBBY":  ("Bed Bath & Beyond",            "bankruptcy_2023"),
    "SPCE":  ("Virgin Galactic",              "bankruptcy_2024"),
    "GOEV":  ("Canoo",                        "bankruptcy_2024"),
    "PNTM":  ("Pontem Network",               "spac_other"),

    # ── High-profile SPACs that unwound 2021-2022 ──
    "PSTH":  ("Pershing Square Tontine",      "spac_liquidated"),
    "IPOF":  ("Social Capital Hedosophia VI", "spac_liquidated"),
    "AJAX":  ("Ajax Financial Acq Corp",      "spac_liquidated"),

    # ── Additional M&A / went-private ──
    "LUMN":  ("Lumen Technologies",           "check_active"),  # still active but distressed
    "SAVE":  ("Spirit Airlines",              "bankruptcy_2024"),
    "VICI":  ("VICI Properties",              "check_active"),  # REIT, probably still active
    "HSKA":  ("Heska Corp",                   "check_active"),
    "EVBG":  ("Everbridge",                   "ma_private_2023"),
    "PCOR":  ("Procore Technologies",         "check_active"),
    "SAIL":  ("SailPoint Technologies",       "ma_private_2022"),
    "BLKB":  ("Blackbaud",                    "check_active"),
    "IIVI":  ("II-VI Inc",                    "ma_coherent_2022"),  # merged into COHR
    "ZETA":  ("Zeta Global",                  "check_active"),
    "ACI":   ("Albertsons",                   "check_active"),  # merger with Kroger blocked
}


def fetch_json(url: str) -> tuple[int, list | dict | str]:
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:200]
        return e.code, body
    except Exception as e:
        return -1, str(e)


def parse_date(s: str | None) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(str(s)[:10])
    except (ValueError, TypeError):
        return None


def get_profile(sym: str) -> dict | None:
    status, body = fetch_json(f"{BASE}/profile?symbol={sym}&apikey={FMP_KEY}")
    if status != 200 or not isinstance(body, list) or not body:
        return None
    return body[0]


def check_bars(sym: str, from_: str = "2021-01-01", to: str = "2021-12-31") -> int:
    """Return number of bars FMP has for symbol in date range."""
    status, body = fetch_json(
        f"{BASE}/historical-price-eod/full?symbol={sym}&from={from_}&to={to}&apikey={FMP_KEY}"
    )
    if status != 200:
        return 0
    if isinstance(body, list):
        return len(body)
    if isinstance(body, dict):
        rows = body.get(list(body.keys())[0], []) if body else []
        return len(rows)
    return 0


def sep(t: str) -> None:
    print(); print("=" * 78); print(t); print("=" * 78)


def main() -> int:
    if not FMP_KEY:
        print("FMP_API_KEY not set; source .env")
        return 1
    if not UNIVERSE_PATH.exists():
        print(f"universe.parquet not found at {UNIVERSE_PATH}")
        return 1

    uni = pl.read_parquet(UNIVERSE_PATH)
    existing_syms = set(uni["symbol"].to_list()) if "symbol" in uni.columns else set()
    print(f"Current universe: {len(existing_syms)} symbols")
    print(f"Seed list: {len(SEED)} symbols to validate\n")

    validated: list[dict] = []
    skipped_active = []
    skipped_existing = []
    skipped_foreign = []
    skipped_no_bars = []
    errors = []

    sep("STAGE 1+2 — Profile + Bars Validation")

    for sym, (desc, category) in SEED.items():
        if sym in existing_syms:
            skipped_existing.append(sym)
            print(f"  {sym:<8s} SKIP (already in universe)")
            time.sleep(0.05)
            continue

        time.sleep(SLEEP_S)
        profile = get_profile(sym)
        if profile is None:
            errors.append(sym)
            print(f"  {sym:<8s} ERROR — profile returned empty/error")
            continue

        is_active    = profile.get("isActivelyTrading", True)
        exchange     = (profile.get("exchange") or "").upper()
        name         = profile.get("companyName", desc)
        ipo_date     = parse_date(profile.get("ipoDate"))
        market_cap   = profile.get("marketCap") or 0
        sector       = profile.get("sector") or ""
        industry     = profile.get("industry") or ""
        currency     = profile.get("currency") or "USD"
        is_etf       = bool(profile.get("isEtf", False))
        is_adr       = bool(profile.get("isAdr", False))

        if is_active:
            skipped_active.append(sym)
            print(f"  {sym:<8s} SKIP (still actively trading)  exchange={exchange}")
            continue

        if exchange not in US_EXCHANGES:
            skipped_foreign.append(sym)
            print(f"  {sym:<8s} SKIP (foreign exchange: {exchange})")
            continue

        # Quick bars check — at least 1 bar anywhere in 2021-2024
        time.sleep(SLEEP_S)
        n_bars_2021 = check_bars(sym, "2021-01-01", "2021-12-31")
        n_bars_2022 = 0
        if n_bars_2021 == 0:
            time.sleep(SLEEP_S)
            n_bars_2022 = check_bars(sym, "2022-01-01", "2022-12-31")

        n_bars = n_bars_2021 + n_bars_2022
        if n_bars == 0:
            skipped_no_bars.append(sym)
            print(f"  {sym:<8s} SKIP (no bars in 2021-2022)  exchange={exchange}  active={is_active}")
            continue

        validated.append({
            "symbol":        sym,
            "name":          name,
            "exchange":      exchange,
            "asset_class":   "us_equity",
            "alpaca_status": "inactive",
            "tradable":      False,
            "last_bar_date": None,
            "market_cap":    market_cap,
            "sector":        sector,
            "industry":      industry,
            "ipo_date":      ipo_date,
            "is_etf":        is_etf,
            "is_adr":        is_adr,
            "security_type": None,
            "_category":     category,
            "_n_bars_2021":  n_bars_2021,
            "_n_bars_2022":  n_bars_2022,
        })
        print(f"  {sym:<8s} OK   exchange={exchange}  bars_2021={n_bars_2021}  bars_2022={n_bars_2022}  cap={market_cap/1e9:.1f}B  cat={category}")

    # ── Write CSV report ─────────────────────────────────────────────────────
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUT_CSV.open("w", newline="") as f:
        all_fields = list(validated[0].keys()) if validated else ["symbol"]
        w = csv.DictWriter(f, fieldnames=all_fields)
        w.writeheader()
        w.writerows(validated)

    # ── Scope report ─────────────────────────────────────────────────────────
    sep("SCOPE REPORT")
    print(f"  Validated (will append): {len(validated)}")
    print(f"  Skipped — already in universe: {len(skipped_existing)} {skipped_existing}")
    print(f"  Skipped — still active: {len(skipped_active)} {skipped_active}")
    print(f"  Skipped — foreign exchange: {len(skipped_foreign)} {skipped_foreign}")
    print(f"  Skipped — no bars 2021-2022: {len(skipped_no_bars)} {skipped_no_bars}")
    print(f"  Errors: {len(errors)} {errors}")

    if not validated:
        print("\n  Nothing to append. Done.")
        return 0

    print("\n  Validated symbols:")
    for v in validated:
        print(f"    {v['symbol']:<8s} {v['name']:<35s} {v['_category']}")

    # ── Append to universe.parquet ───────────────────────────────────────────
    sep("STAGE 3 — Append to universe.parquet")

    new_rows = []
    for v in validated:
        new_rows.append({
            "symbol":        v["symbol"],
            "name":          v["name"],
            "exchange":      v["exchange"],
            "asset_class":   v["asset_class"],
            "alpaca_status": v["alpaca_status"],
            "tradable":      v["tradable"],
            "last_bar_date": v["last_bar_date"],
            "market_cap":    float(v["market_cap"]) if v["market_cap"] else None,
            "sector":        v["sector"] or None,
            "industry":      v["industry"] or None,
            "ipo_date":      v["ipo_date"],
            "is_etf":        v["is_etf"],
            "is_adr":        v["is_adr"],
            "security_type": None,
        })

    new_df = pl.DataFrame(new_rows, schema={
        "symbol":        pl.Utf8,
        "name":          pl.Utf8,
        "exchange":      pl.Utf8,
        "asset_class":   pl.Utf8,
        "alpaca_status": pl.Utf8,
        "tradable":      pl.Boolean,
        "last_bar_date": pl.Date,
        "market_cap":    pl.Float64,
        "sector":        pl.Utf8,
        "industry":      pl.Utf8,
        "ipo_date":      pl.Date,
        "is_etf":        pl.Boolean,
        "is_adr":        pl.Boolean,
        "security_type": pl.Utf8,
    })

    # Double-check idempotency (in case universe changed between start and now)
    new_df = new_df.filter(~pl.col("symbol").is_in(list(existing_syms)))

    combined = pl.concat([uni, new_df], how="diagonal")
    combined.write_parquet(UNIVERSE_PATH)

    print(f"  universe.parquet: {len(existing_syms)} → {combined.height} symbols (+{len(new_df)})")
    print(f"  CSV report: {OUT_CSV}")
    print("\n  Next steps:")
    print("    1. Run targeted sync for validated symbols (bars + fundamentals)")
    print("       python -m scripts.sync_fundamentals --symbols " +
          ",".join(v['symbol'] for v in validated))
    print("    2. Re-run pit_anchor_audit to verify clean cache")
    print("    3. Move to IS reframe + H1 override")
    return 0


if __name__ == "__main__":
    sys.exit(main())
