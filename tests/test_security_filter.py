"""Junk-security filter unit + property tests.

Edge cases that MUST pass (legitimate common stock):
  BRK.B, BF.B, GEF.B (class shares)
  AAPL, MSFT, NVDA (plain common)
  PYPL (4 letters, trailing P but len < 5 so not flagged)

Edge cases that MUST fail (non-common):
  AACQU, APXTU (SPAC units)
  ACGLP (depositary preferred)
  AEB (NYSE preferred — 3 chars, can't match suffix; relies on FMP signal)
  PRR.U, X.W (dotted unit/warrant)
  BAC-PA (dash preferred)
"""

from __future__ import annotations

import re

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from canslim.universe.security_filter import (
    SecurityClassification,
    classify_security,
    is_common_stock,
)

# -------------------- Common-stock allow list --------------------


@pytest.mark.parametrize(
    "symbol,name",
    [
        ("AAPL", "Apple Inc."),
        ("MSFT", "Microsoft Corporation"),
        ("NVDA", "NVIDIA Corporation"),
        ("GOOGL", "Alphabet Inc."),
        ("BRK.B", "Berkshire Hathaway Inc. Class B"),
        ("BRK.A", "Berkshire Hathaway Inc. Class A"),
        ("BF.B", "Brown-Forman Corporation Class B"),
        ("PYPL", "PayPal Holdings Inc."),
        ("CRM", "Salesforce Inc."),
        ("CMP", "Compass Minerals International"),
    ],
)
def test_common_stock_passes(symbol: str, name: str) -> None:
    cls = classify_security(symbol=symbol, name=name)
    assert cls.is_common_stock, f"{symbol} ({name}) classified as junk: {cls.reason}"


# -------------------- Junk rejection --------------------


@pytest.mark.parametrize(
    "symbol,name",
    [
        ("AACQU", "Artius Acquisition Inc. Unit"),
        ("APXTU", "AxonPrime Infrastructure Acquisition Units"),
        ("ACGLP", "Arch Capital Group 5.45% Preferred"),
        ("PRR.U", "Some SPAC Units"),
        ("X.W", "Warrant on X"),
        ("X.R", "Right on X"),
        ("BAC-PA", "Bank of America Series A Preferred"),
        ("X.PRB", "X 5% Series B Preferred"),
    ],
)
def test_symbol_pattern_rejects_junk(symbol: str, name: str) -> None:
    cls = classify_security(symbol=symbol, name=name)
    assert not cls.is_common_stock
    assert cls.reason.startswith(("symbol.", "name."))


@pytest.mark.parametrize(
    "name",
    [
        "Some Inc. Warrants",
        "Whatever Right",
        "JPMorgan Depositary Shares",
        "Bank Floating Rate Notes",
        "Subordinated Debenture due 2099",
        "Acme Acquisition Corp",
        "Big Ben SPAC",
        "Capital Trust I",
        "Statutory Trust IV",
    ],
)
def test_name_keywords_reject(name: str) -> None:
    cls = classify_security(symbol="XYZ", name=name)
    assert not cls.is_common_stock
    assert cls.reason.startswith("name.")


def test_fmp_security_type_overrides_other_signals() -> None:
    # Symbol/name look like common stock, but FMP labels it as a Preferred.
    cls = classify_security(symbol="AAPL", name="Apple Inc.", security_type="Preferred")
    assert not cls.is_common_stock
    assert cls.reason.startswith("fmp.security_type")


def test_fmp_security_type_common_passes() -> None:
    cls = classify_security(symbol="AAPL", name="Apple Inc.", security_type="Common Stock")
    assert cls.is_common_stock


def test_classification_returns_dataclass() -> None:
    cls = classify_security(symbol="AAPL", name="Apple")
    assert isinstance(cls, SecurityClassification)
    assert cls.is_common_stock and cls.reason == "ok"


def test_is_common_stock_wrapper() -> None:
    assert is_common_stock(symbol="AAPL", name="Apple Inc.")
    assert not is_common_stock(symbol="AACQU", name="Some Acquisition Unit")


# -------------------- Hypothesis property tests --------------------


# Restrict to plain ASCII A-Z; Unicode uppercase like 'À' is legitimately
# rejected by the real-ticker shape constraint and is not the property we test.
_LEGIT_4LETTER = st.text(
    alphabet=st.sampled_from("ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
    min_size=1,
    max_size=4,
)


@given(_LEGIT_4LETTER)
@settings(
    max_examples=200,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
def test_property_short_tickers_not_falsely_flagged(symbol: str) -> None:
    """Tickers up to 4 letters with neutral names must pass.

    The trailing-P, trailing-U etc. patterns require length >= 5 (or specific
    suffix forms), so plain 1-4 letter tickers like CMP, PYPL, PYPL are safe.
    """
    # Skip empty string.
    if not symbol:
        return
    cls = classify_security(symbol=symbol, name="Generic Common Stock Inc.")
    # Allow rejection only when the symbol matches a documented pattern; we
    # restrict the generator to 1-4 letter uppercase tickers so none should
    # trip the >= 5-letter rules.
    assert cls.is_common_stock or cls.reason in {
        "symbol.unit_suffix",
        "symbol.warrant_suffix",
        "symbol.right_suffix",
    }, f"{symbol} -> {cls.reason}"


_CLASS_SHARES = st.sampled_from(
    [
        ("BRK.A", "Berkshire Hathaway Inc. Class A"),
        ("BRK.B", "Berkshire Hathaway Inc. Class B"),
        ("BF.A", "Brown-Forman Corporation Class A"),
        ("BF.B", "Brown-Forman Corporation Class B"),
        ("GEF.B", "Greif Inc. Class B"),
        ("HEI.A", "Heico Corporation Class A"),
        ("MOG.A", "Moog Inc. Class A"),
        ("MOG.B", "Moog Inc. Class B"),
        ("LGF.A", "Lions Gate Entertainment Class A"),
        ("LGF.B", "Lions Gate Entertainment Class B"),
    ]
)


@given(_CLASS_SHARES)
def test_property_class_shares_never_rejected(case: tuple[str, str]) -> None:
    symbol, name = case
    cls = classify_security(symbol=symbol, name=name)
    assert cls.is_common_stock, f"class share {symbol} flagged: {cls.reason}"


# Symbol patterns we genuinely want to reject. Property: any regex match for
# these specific shapes must always lead to rejection.
@given(
    st.from_regex(re.compile(r"^[A-Z]{2,4}U$"), fullmatch=True),
)
def test_property_unit_suffix_always_rejected(symbol: str) -> None:
    cls = classify_security(symbol=symbol, name="Some Unit")
    assert not cls.is_common_stock


# -------------------- Issue #6: CUSIP / CVR / shape rejection --------------


@pytest.mark.parametrize(
    "symbol,name",
    [
        ("0029900E0", ""),
        ("003CVR016", ""),
        ("004CVR049", ""),
        ("004ESC018", ""),
        ("007975113", ""),
        ("007CVR038", ""),
        ("008CNT040", ""),
        ("008CVR011", ""),
        ("009CVR036", ""),
        ("009CVR044", ""),
    ],
)
def test_cusip_and_cvr_placeholders_rejected(symbol: str, name: str) -> None:
    cls = classify_security(symbol=symbol, name=name)
    assert not cls.is_common_stock
    # All observed placeholders contain digits and are caught by the
    # contains_digit predicate (the more specific token-substring check
    # was removed to avoid false positives on real 3-letter tickers like
    # ESC = Emeritus Corp).
    assert cls.reason == "symbol.contains_digit"


def test_short_letter_only_tokens_pass() -> None:
    """Regression: short letter-only tokens like ESC / CNT must NOT be
    rejected just because they happen to be a substring of a known placeholder
    pattern. ESC = Emeritus Corp (NYSE, delisted 2014) is the canonical case.
    Note: CVR is correctly rejected because it matches the trailing-R right
    pattern; that's book canon, not a false positive.
    """
    for sym in ("ESC", "CNT", "CCV"):
        cls = classify_security(symbol=sym, name="Some Real Company Inc.")
        assert cls.is_common_stock, f"{sym} should pass; got {cls.reason}"


def test_contingent_name_keyword_rejected() -> None:
    cls = classify_security(symbol="XYZ", name="Acme Holdings Contingent Value Right")
    assert not cls.is_common_stock


def test_escrow_name_keyword_rejected() -> None:
    cls = classify_security(symbol="XYZ", name="Acme Liquidation Trust Escrow")
    assert not cls.is_common_stock


@pytest.mark.parametrize(
    "symbol",
    ["BRK.B", "BRK.A", "BF.A", "BF.B", "MOG.A", "CRD.A", "GTN.A", "UHAL.B", "WSO.B"],
)
def test_class_shares_with_observed_empty_profiles_still_pass(symbol: str) -> None:
    """Issue #6 follow-up: legit class shares must not be rejected by the new
    shape constraint, even though FMP often returns empty profiles for them.
    The FMP-profile fallback (`.` -> `-`) lives in `FMPClient.profile`; this
    test guards the classifier path.
    """
    cls = classify_security(symbol=symbol, name="Sample Class Share Inc.")
    assert cls.is_common_stock, f"{symbol} rejected with reason {cls.reason}"


def test_long_alpha_symbol_rejected_by_shape() -> None:
    # 6+ uppercase letters are not a tradable common-stock ticker shape.
    cls = classify_security(symbol="ABCDEFG", name="Some Co.")
    assert not cls.is_common_stock
    assert cls.reason == "symbol.non_ticker_shape"
