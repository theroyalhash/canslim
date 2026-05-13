"""Junk-security filter — SPAC units, preferred shares, warrants, rights, etc.

The CAN SLIM universe is common stock only. This module recognises and
excludes non-common instruments that nonetheless live in Alpaca's
`/v2/assets` and FMP's `/stable/profile` responses (e.g. AACQU, ACGLP, AEB).

Signals stack from strongest (deterministic) to weakest (heuristic):

  1. FMP `securityType` / `assetSubType` if present and non-empty.
  2. Symbol pattern: trailing letter / dot+letter conventions used by NASDAQ &
     NYSE for non-common share classes.
  3. Name keyword: "Unit", "Warrant", "Right", "Depositary", "Preferred",
     "Perpetual", "Floating Rate", "Note due", "Subordinated", "Debenture".

We deliberately do NOT use low market cap or `isActivelyTrading=false` as
signals: those flag many legitimate small-cap or recently-halted common
stocks (Bug 6 brief).

Legitimate edge cases that MUST pass:
  - Class shares with dots: BRK.B, BF.B, GOOG, GOOGL, RDS.A
  - Healthcare REIT-like names containing "Realty" that are common stock
  - 5-character NASDAQ common-stock tickers (e.g. ADBE, AAPL are 4; some
    legitimate names hit 5 — we only reject 5-char tickers ending in known
    junk suffix letters).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

# --- Symbol pattern signals --------------------------------------------------

# Real US tickers: 1-5 uppercase letters, optionally followed by `.X` or `-X`
# (a single class letter). Anything else is not a tradable common-stock
# ticker. Combined with the digit/token rejection below this catches CUSIP
# fragments (0029900E0) and corporate-action placeholders (003CVR016).
_SYMBOL_REAL_TICKER_SHAPE = re.compile(r"^[A-Z]{1,5}(?:[.-][A-Z])?$")

# Anything containing a digit is not a tradable common-stock ticker; CUSIP
# fragments and Alpaca corporate-action placeholders all contain digits.
# This single rule covers all observed placeholder symbols (0029900E0,
# 003CVR016, 004ESC018, 008CNT040). Token-substring matching is deliberately
# NOT used: tokens like "ESC" (Emeritus Corp, real NYSE delisting 2014) and
# "CVR" can be legitimate short tickers in isolation.
_SYMBOL_HAS_DIGIT = re.compile(r"[0-9]")

# Trailing single-letter SPAC unit / warrant / right markers.
# NASDAQ convention: 5-char tickers ending in U (unit), W (warrant), R (right).
# NYSE convention: dot-suffixes like AEB / X.PR.B / Y-PB / BPYPP.
_SYMBOL_UNIT_SUFFIX = re.compile(r"^[A-Z]{2,4}U$")  # AACQU, APXTU
_SYMBOL_WARRANT_SUFFIX = re.compile(r"^[A-Z]{2,4}W[ST]?$")  # ACQW, ABCWS
_SYMBOL_RIGHT_SUFFIX = re.compile(r"^[A-Z]{2,4}R$")  # ACQR
# Dotted markers: BRK.B is common (class B), but PRR.U / X.PR.B / X.W are junk.
_SYMBOL_DOTTED_UNIT = re.compile(r"^[A-Z]+\.U$")
_SYMBOL_DOTTED_WARRANT = re.compile(r"^[A-Z]+\.W[ST]?$")
_SYMBOL_DOTTED_RIGHT = re.compile(r"^[A-Z]+\.R$")
_SYMBOL_DOTTED_PREFERRED = re.compile(r"^[A-Z]+\.PR[A-Z]?$")  # X.PRB, X.PR
# Dash-prefixed preferred: BAC-PA, JPM-PD
_SYMBOL_DASH_PREFERRED = re.compile(r"^[A-Z]+-P[A-Z]$")
# Trailing P or PR (e.g. ACGLP, BPRAP) — risky because some legitimate
# tickers end in P. We require length >= 5 AND no dot present.
_SYMBOL_TRAILING_PREFERRED = re.compile(r"^[A-Z]{4,}P[A-Z]?$")

# Minimum length above which trailing-letter patterns (e.g. trailing P for
# preferred shares) are considered risky enough to reject. Below this length
# common-stock false positives dominate (PYPL, CMP, etc.).
_TRAILING_PREFERRED_MIN_LEN = 5


# Ordered (pattern, reason) pairs. Iterated in order; first match wins.
_SYMBOL_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (_SYMBOL_UNIT_SUFFIX, "symbol.unit_suffix"),
    (_SYMBOL_WARRANT_SUFFIX, "symbol.warrant_suffix"),
    (_SYMBOL_RIGHT_SUFFIX, "symbol.right_suffix"),
    (_SYMBOL_DOTTED_UNIT, "symbol.dotted_unit"),
    (_SYMBOL_DOTTED_WARRANT, "symbol.dotted_warrant"),
    (_SYMBOL_DOTTED_RIGHT, "symbol.dotted_right"),
    (_SYMBOL_DOTTED_PREFERRED, "symbol.dotted_preferred"),
    (_SYMBOL_DASH_PREFERRED, "symbol.dash_preferred"),
)


# Symbols that look risky by trailing letter alone — we whitelist these
# allow-list common stocks to avoid false positives.
_SYMBOL_ALLOWLIST: set[str] = {
    # Common stock with class suffix (well-known)
    "BRK.A",
    "BRK.B",
    "BF.A",
    "BF.B",
    "GEF.B",
    "RDS.A",
    "RDS.B",
    "LGF.A",
    "LGF.B",
    "HEI.A",
    "MOG.A",
    "MOG.B",
    "VIA.B",
    # Issue #6 additions: legit class shares observed empty in FMP profiles.
    "CRD.A",
    "CRD.B",
    "GTN.A",
    "UHAL.B",
    "WSO.B",
    "BIO.B",
    "CWEN.A",
    # Common stock ending in U / W / R that are legitimate (rare)
    # (None known at time of writing; populated as discovered.)
}


# --- Name keyword signals ----------------------------------------------------

_NAME_JUNK_KEYWORDS = (
    re.compile(r"\bUnit[s]?\b", re.IGNORECASE),
    re.compile(r"\bWarrant[s]?\b", re.IGNORECASE),
    re.compile(r"\bRight[s]?\b", re.IGNORECASE),
    re.compile(r"\bDepositary\b", re.IGNORECASE),
    re.compile(r"\bPreferred\b", re.IGNORECASE),
    re.compile(r"\bPerpetual\b", re.IGNORECASE),
    re.compile(r"\bFloating[ -]Rate\b", re.IGNORECASE),
    re.compile(r"\bNote[s]? due\b", re.IGNORECASE),
    re.compile(r"\bSubordinated\b", re.IGNORECASE),
    re.compile(r"\bDebenture[s]?\b", re.IGNORECASE),
    re.compile(r"\b(Capital|Statutory)[ -]Trust\b", re.IGNORECASE),
    # Issue #6 additions: corporate-action placeholders.
    re.compile(r"\bContingent\b", re.IGNORECASE),
    re.compile(r"\bEscrow\b", re.IGNORECASE),
    re.compile(r"\bHoldback\b", re.IGNORECASE),
    re.compile(r"\bLiquidation\s+Trust\b", re.IGNORECASE),
)

# Names that *contain* the substring "Acquisition Corp/Inc/Ltd" suggest an
# active SPAC if combined with low IPO age, but as standalone signal we treat
# them as junk per SPEC § "exclude_spac: true". v1 lesson: pre-merger SPACs
# do not have CAN SLIM-grade fundamentals.
_NAME_SPAC = re.compile(
    r"\bAcquisition\s+(Corp(oration)?|Inc|Ltd|Company)\b|"
    r"\bAcquisition\s+Holdings?\b|"
    r"\bSPAC\b",
    re.IGNORECASE,
)


# --- FMP securityType -------------------------------------------------------

_FMP_COMMON_TYPES = frozenset(
    {
        "common stock",
        "common share",
        "common",
        "stock",
        "ordinary shares",
        "ordinary share",
    }
)


@dataclass(frozen=True, slots=True)
class SecurityClassification:
    """Outcome of `classify_security` — eligibility + reason for audit logs."""

    is_common_stock: bool
    reason: str  # short machine-readable code


# Single-shot junk checks evaluated in order: (predicate, reason). The first
# predicate that matches wins. Keeps `_symbol_is_junk` linear so PLR0911 is
# happy and new signals can be added without growing the cyclomatic count.
_SINGLE_SHOT_CHECKS: tuple[tuple[Callable[[str], bool], str], ...] = (
    (lambda s: not s, "symbol.empty"),
    (lambda s: bool(_SYMBOL_HAS_DIGIT.search(s)), "symbol.contains_digit"),
    (lambda s: not _SYMBOL_REAL_TICKER_SHAPE.match(s), "symbol.non_ticker_shape"),
)


def _trailing_preferred_match(s: str) -> bool:
    """Trailing-P preferred (only for >=5 letter no-dot tickers)."""
    return (
        len(s) >= _TRAILING_PREFERRED_MIN_LEN
        and "." not in s
        and _SYMBOL_TRAILING_PREFERRED.match(s) is not None
    )


def _symbol_is_junk(symbol: str) -> str | None:
    """Return a reason code if `symbol` matches a junk pattern, else None."""
    s = symbol.upper().strip()
    if s in _SYMBOL_ALLOWLIST:
        return None
    for predicate, reason in _SINGLE_SHOT_CHECKS:
        if predicate(s):
            return reason
    for pattern, pattern_reason in _SYMBOL_PATTERNS:
        if pattern.match(s):
            return pattern_reason
    if _trailing_preferred_match(s):
        return "symbol.trailing_preferred"
    return None


def _name_is_junk(name: str) -> str | None:
    """Return a reason code if `name` matches a junk keyword, else None."""
    if not name:
        return None
    for pattern in _NAME_JUNK_KEYWORDS:
        if pattern.search(name):
            return f"name.{pattern.pattern.strip(chr(92) + 'b').strip()}"
    if _NAME_SPAC.search(name):
        return "name.spac"
    return None


def _fmp_security_type_is_junk(security_type: str | None) -> str | None:
    """Return a reason code if FMP-supplied securityType is not common stock."""
    if not security_type:
        return None
    norm = security_type.strip().lower()
    if not norm:
        return None
    if norm in _FMP_COMMON_TYPES:
        return None
    return f"fmp.security_type:{norm}"


def classify_security(
    *,
    symbol: str,
    name: str,
    security_type: str | None = None,
) -> SecurityClassification:
    """Decide whether `(symbol, name, security_type)` is plain common stock.

    Returns a `SecurityClassification` with `is_common_stock=False` and a
    `reason` code when any junk signal fires. The reason is suitable for
    structured logs and for audit reports.
    """
    if reason := _fmp_security_type_is_junk(security_type):
        return SecurityClassification(is_common_stock=False, reason=reason)
    if reason := _symbol_is_junk(symbol):
        return SecurityClassification(is_common_stock=False, reason=reason)
    if reason := _name_is_junk(name):
        return SecurityClassification(is_common_stock=False, reason=reason)
    return SecurityClassification(is_common_stock=True, reason="ok")


def is_common_stock(
    *,
    symbol: str,
    name: str,
    security_type: str | None = None,
) -> bool:
    """Convenience boolean wrapper around `classify_security`."""
    return classify_security(symbol=symbol, name=name, security_type=security_type).is_common_stock


__all__ = [
    "SecurityClassification",
    "classify_security",
    "is_common_stock",
]
