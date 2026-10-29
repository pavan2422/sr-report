"""Failure taxonomy: map each non-successful transaction to a category.

The keyword rules are a STARTING POINT based on common Indian payments error text
(NPCI UPI response codes, ISO-8583 card responses, net-banking messages). They are
deliberately easy to edit: rules are checked top to bottom against the upper-cased
text "<pgerrorcode> | <cferrordescription> | <txmsg>", first match wins.

Use the Data Quality page ("Unclassified failure messages") to see what still falls
through and extend RULES accordingly.
"""
from __future__ import annotations

import polars as pl

from .constants import FAILED, INCOMPLETE_STATUSES, SUCCESS, USER_DROPPED

# (category, [regex alternatives]) -- regexes are case-insensitive via upper-casing.
RULES: list[tuple[str, list[str]]] = [
    ("RISK / FRAUD", [r"FRAUD", r"RISK", r"BLOCKED", r"SUSPECT", r"VELOCITY", r"BLACKLIST",
                      r"\bRESTRICTED"]),
    ("CUSTOMER", [r"INSUFFICIENT", r"\bZ9\b", r"MPIN", r"\bZM\b", r"INCORRECT PIN", r"WRONG PIN",
                  r"INVALID PIN", r"\bOTP\b", r"AUTHENTICATION FAIL", r"AUTHN", r"3DS", r"LIMIT EXCEEDED",
                  r"EXCEEDS", r"\bZ8\b", r"\bZ7\b", r"EXPIRED CARD", r"CARD EXPIRED", r"DECLINED BY (THE )?(USER|CUSTOMER|PAYER)",
                  r"INVALID VPA", r"VPA NOT", r"INVALID CARD", r"INVALID CVV", r"\bCVV\b", r"PAYER", r"\bU69\b",
                  r"COLLECT REQUEST EXPIRED", r"\bXH\b", r"\bXJ\b"]),
    ("ISSUER / BANK", [r"\bU30\b", r"DEBIT HAS FAILED", r"ISSUER", r"BANK (SERVER|IS )?(DOWN|UNAVAILABLE|NOT AVAILABLE)",
                       r"BNK_DOWN", r"DO NOT HONOU?R", r"\b05\b", r"\b91\b", r"\bU09\b", r"\bU16\b", r"REMITTER",
                       r"\bCBS\b", r"BENEFICIARY BANK", r"BANK DECLINED"]),
    ("PG / TECHNICAL", [r"TIME(D)? ?OUT", r"TIMEOUT", r"GATEWAY", r"INTERNAL (SERVER )?ERROR", r"CONNECTION",
                        r"SYSTEM ERROR", r"TECHNICAL", r"\bU68\b", r"SWITCH", r"NETWORK ERROR", r"\b5\d\d\b"]),
    ("CONFIG / MERCHANT", [r"NOT ENABLED", r"NOT ALLOWED", r"INVALID MERCHANT", r"MERCHANT", r"TERMINAL",
                           r"NOT SUPPORTED", r"CONFIG", r"MCC"]),
]


def failure_category_expr(text: pl.Expr, status: pl.Expr) -> pl.Expr:
    """Polars expression returning the failure category for each row."""
    t = text.fill_null("").str.to_uppercase()
    expr = pl.when(status == SUCCESS).then(pl.lit(None, dtype=pl.Utf8))
    expr = expr.when(status == USER_DROPPED).then(pl.lit("USER DROPPED"))
    expr = expr.when(status.is_in(list(INCOMPLETE_STATUSES))).then(pl.lit("PENDING / INCOMPLETE"))
    for cat, pats in RULES:
        expr = expr.when(t.str.contains("(" + "|".join(pats) + ")")).then(pl.lit(cat))
    return expr.when(status == FAILED).then(pl.lit("UNCLASSIFIED")).otherwise(pl.lit("OTHER STATUS"))
