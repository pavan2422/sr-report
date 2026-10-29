"""Run the ORIGINAL app.py report logic headlessly (no Streamlit UI) for golden comparisons.

The sheet-spec logic below is copied verbatim from the nested _make_sheet_specs()
in the original render_report_tab(), because it is not importable on its own.
"""
from __future__ import annotations

import io
import warnings

import pandas as pd
import polars as pl

warnings.filterwarnings("ignore")

import tests.legacy_app as L  # noqa: E402  (st.* calls are no-ops in bare mode)

BASE_BREAKDOWNS = {
    "Paymode": ["paymentmode"], "PG": ["pg"], "Bank": ["bankname"],
    "Paymode+PG": ["paymentmode", "pg"], "Paymode+Bank": ["paymentmode", "bankname"],
    "Paymode+PG+Bank": ["paymentmode", "pg", "bankname"],
}


def _make_sheet_specs(cur, tcol, report_type):
    CARD_MODES = L.CARD_MODES
    tgrp = [tcol] if tcol else []
    specs = {}
    if report_type == "Overview":
        specs["SR Overall"] = ([], cur)
    else:
        specs[f"SR {report_type}"] = (tgrp, cur)
    for nm, gcols in BASE_BREAKDOWNS.items():
        if all(c in cur.columns for c in gcols):
            specs[f"SR by {nm}"] = (gcols + tgrp, cur)
    specs["SR by Paymode"] = (tgrp + ["paymentmode"], cur)
    if "cardtype" in cur.columns:
        specs["SR by Card Type"] = (tgrp + ["paymentmode", "cardtype"], cur.filter(pl.col("paymentmode").is_in(list(CARD_MODES))))
    if "upi_handle" in cur.columns:
        hdf = cur.filter(pl.col("upi_handle").is_not_null())
        if hdf.height > 0:
            specs["SR by UPI Handle"] = (tgrp + ["paymentmode", "upi_handle"], hdf)
    if "psp_app" in cur.columns:
        psp = cur.filter(pl.col("psp_app").is_not_null())
        if psp.height > 0:
            specs["SR by PSP App"] = (tgrp + ["paymentmode", "psp_app"], psp)
    if "bank_tier" in cur.columns:
        btd = cur.filter(pl.col("paymentmode") == "NET_BANKING")
        if btd.height > 0:
            specs["SR by Bank Tier"] = (tgrp + ["paymentmode", "bank_tier"], btd)
    if "card_category" in cur.columns:
        ccd = cur.filter(pl.col("paymentmode").is_in(list(CARD_MODES)))
        if ccd.height > 0:
            specs["SR by Card Geo"] = (tgrp + ["paymentmode", "card_category"], ccd)
    if "amount_category" in cur.columns:
        specs["SR by Amount Category"] = (tgrp + ["paymentmode", "amount_category"], cur)
    return specs


def legacy_load(path: str) -> pl.DataFrame:
    with open(path, "rb") as f:
        return L.load_and_preprocess.__wrapped__(f.read()) if hasattr(L.load_and_preprocess, "__wrapped__") else L.load_and_preprocess(f.read())


def legacy_reports(df: pl.DataFrame) -> dict[str, dict[str, pd.DataFrame]]:
    num_merchants = df.select(pl.col("merchantid").n_unique()).item()
    out = {}
    for rt, tcol in {"Overview": None, "Daily": "Day", "Weekly": "Week", "Monthly": "Month"}.items():
        specs = _make_sheet_specs(df, tcol, rt)
        buf = L._build_report_excel(specs, BASE_BREAKDOWNS, df, tcol, rt, num_merchants)
        out[rt] = pd.read_excel(io.BytesIO(buf.getvalue()), sheet_name=None)
    return out
