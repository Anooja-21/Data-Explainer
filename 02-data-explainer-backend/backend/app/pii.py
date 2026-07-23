"""
Lightweight, regex-based PII detection and masking.

Per PRD edge case #10: uploaded files may contain PII (emails, SSNs, credit
card numbers). We scan sampled cell values, flag the dataset if matches are
found, and mask any matching substrings before that text is ever included
in a prompt sent to the LLM.
"""
from __future__ import annotations

import re

import pandas as pd

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
CREDIT_CARD_RE = re.compile(r"\b(?:\d[ -]?){13,16}\b")
PHONE_RE = re.compile(r"\b(\+?\d{1,2}[ -]?)?(\(?\d{3}\)?[ -]?)\d{3}[ -]?\d{4}\b")

PII_PATTERNS = {
    "email": EMAIL_RE,
    "ssn": SSN_RE,
    "credit_card": CREDIT_CARD_RE,
    "phone": PHONE_RE,
}


def _luhn_valid(number: str) -> bool:
    digits = [int(d) for d in re.sub(r"[ -]", "", number)]
    if len(digits) < 13:
        return False
    checksum = 0
    parity = len(digits) % 2
    for i, digit in enumerate(digits):
        if i % 2 == parity:
            digit *= 2
            if digit > 9:
                digit -= 9
        checksum += digit
    return checksum % 10 == 0


def detect_pii_in_text(text: str) -> set[str]:
    found: set[str] = set()
    if EMAIL_RE.search(text):
        found.add("email")
    if SSN_RE.search(text):
        found.add("ssn")
    for match in CREDIT_CARD_RE.findall(text):
        if _luhn_valid(match):
            found.add("credit_card")
            break
    return found


def mask_text(text: str) -> str:
    masked = EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    masked = SSN_RE.sub("[REDACTED_SSN]", masked)

    def _cc_sub(m: re.Match) -> str:
        return "[REDACTED_CC]" if _luhn_valid(m.group(0)) else m.group(0)

    masked = CREDIT_CARD_RE.sub(_cc_sub, masked)
    return masked


def scan_dataframe_for_pii(df: pd.DataFrame, sample_rows: int = 200) -> set[str]:
    """Sample up to `sample_rows` rows across text/object columns and return
    the set of PII categories detected anywhere in the sample."""
    found: set[str] = set()
    text_cols = df.select_dtypes(include=["object"]).columns
    if len(text_cols) == 0:
        return found
    sample = df[text_cols].astype(str).head(sample_rows)
    blob = " ".join(sample.values.flatten().tolist())
    found |= detect_pii_in_text(blob)
    return found


def mask_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy of df with PII-looking substrings masked in text columns.
    Only used to sanitize any data that is serialized into an LLM prompt —
    never used for the stored/raw dataset."""
    masked_df = df.copy()
    text_cols = masked_df.select_dtypes(include=["object"]).columns
    for col in text_cols:
        masked_df[col] = masked_df[col].astype(str).map(mask_text)
    return masked_df
