"""Standard SR Excel workbooks (Overview / Daily / Weekly / Monthly / Hourly).

Same sheets, columns and formatting as the original app, with these fixes:
  * periods are ordered chronologically (Week/Month labels used to sort as text/categories)
  * period-over-period deltas compare with the immediately preceding period; a segment that
    did not exist in the previous period gets a blank delta instead of a delta vs an older
    period (first period is blank instead of 0)
  * optional platform-level breakdowns (without merchantid in every grouping)
"""
from __future__ import annotations

import io

import pandas as pd
import polars as pl
from openpyxl.formatting.rule import DataBarRule, FormulaRule
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from ..constants import CARD_MODES
from ..data import period_sort_key
from ..metrics import base as m_base, rollup

EXCEL_MAX_ROWS = 1_048_575
TIME_COLS = ("Day", "Week", "Month", "Hour")
REPORT_TYPES = {"Overview": None, "Daily": "Day", "Weekly": "Week", "Monthly": "Month", "Hourly": "Hour"}
BASE_BREAKDOWNS = {
    "Paymode": ["paymentmode"], "PG": ["pg"], "Bank": ["bankname"],
    "Paymode+PG": ["paymentmode", "pg"], "Paymode+Bank": ["paymentmode", "bankname"],
    "Paymode+PG+Bank": ["paymentmode", "pg", "bankname"],
}
FINEST_COLS = ["merchantid", "paymentmode", "pg", "bankname", "sub_category", "upi_handle", "psp_app",
               "bank_tier", "card_category", "cardtype", "amount_category"]
LEGACY_COLS = ["Volume", "Success", "UserDrops", "Total_Value", "GMV"]


def sheet_specs(cur: pl.DataFrame, tcol: str | None, report_type: str) -> dict:
    """Same sheet list as the original app."""
    tgrp = [tcol] if tcol else []
    cards = list(CARD_MODES)
    specs = {"SR Overall" if report_type == "Overview" else f"SR {report_type}": (tgrp, cur)}
    for nm, gcols in BASE_BREAKDOWNS.items():
        if all(c in cur.columns for c in gcols):
            specs[f"SR by {nm}"] = (gcols + tgrp, cur)
    specs["SR by Paymode"] = (tgrp + ["paymentmode"], cur)
    if "cardtype" in cur.columns:
        specs["SR by Card Type"] = (tgrp + ["paymentmode", "cardtype"], cur.filter(pl.col("paymentmode").is_in(cards)))
    for col, nm in [("upi_handle", "SR by UPI Handle"), ("psp_app", "SR by PSP App")]:
        if col in cur.columns:
            sub = cur.filter(pl.col(col).is_not_null())
            if sub.height:
                specs[nm] = (tgrp + ["paymentmode", col], sub)
    if "bank_tier" in cur.columns:
        sub = cur.filter(pl.col("paymentmode") == "NET_BANKING")
        if sub.height:
            specs["SR by Bank Tier"] = (tgrp + ["paymentmode", "bank_tier"], sub)
    if "card_category" in cur.columns:
        sub = cur.filter(pl.col("paymentmode").is_in(cards))
        if sub.height:
            specs["SR by Card Geo"] = (tgrp + ["paymentmode", "card_category"], sub)
    if "amount_category" in cur.columns:
        specs["SR by Amount Category"] = (tgrp + ["paymentmode", "amount_category"], cur)
    return specs


def _finalise(g: pl.DataFrame, total: int, per_merchant: bool, mt: pl.DataFrame | None) -> pl.DataFrame:
    g = g.with_columns([
        (pl.col("Volume") - pl.col("Success")).alias("Unsuccessful Count"),
        (pl.col("Success") / pl.when(pl.col("Volume") == 0).then(1).otherwise(pl.col("Volume")) * 100).round(2).alias("SR (%)"),
        (pl.col("nd_succ") / pl.when(pl.col("nd_vol") == 0).then(1).otherwise(pl.col("nd_vol")) * 100).round(2).alias("SR without User Drops (%)"),
        (pl.col("Volume") / total * 100).round(2).alias("% of Volume (Global)"),
    ])
    if per_merchant and mt is not None:
        g = g.join(mt, on="merchantid", how="left").with_columns(
            (pl.col("Volume") / pl.when(pl.col("_mt") == 0).then(1).otherwise(pl.col("_mt")) * 100).round(2)
            .alias("% of Volume (Per Merchant)")).drop("_mt")
    keep = [c for c in g.columns if c not in ("Failed", "Incomplete", "nd_succ", "nd_vol")]
    return g.select(keep).sort("Volume", descending=True)


def period_deltas(df: pl.DataFrame, cols: list[str], tcol: str) -> pl.DataFrame:
    """Δ vs the immediately preceding period for the same segment (blank if absent)."""
    if df.is_empty():
        return df
    seg = [c for c in df.columns if c not in TIME_COLS and c in (["merchantid"] + cols)]
    periods = (df.select(pl.col(tcol)).unique().with_columns(period_sort_key(tcol).alias("_k"))
               .sort("_k").with_row_index("_pi").drop("_k"))
    d = df.join(periods, on=tcol, how="left")
    prev = d.select(seg + [(pl.col("_pi") + 1).alias("_pi"), pl.col("Volume").alias("_pv"), pl.col("SR (%)").alias("_ps")])
    d = d.join(prev, on=seg + ["_pi"], how="left", nulls_equal=True)
    d = d.with_columns([
        (pl.col("Volume").cast(pl.Int64) - pl.col("_pv").cast(pl.Int64)).alias("Volume Δ"),
        ((pl.col("Volume") / pl.col("_pv") - 1) * 100).round(2).alias("Volume % Change"),
        (pl.col("SR (%)") - pl.col("_ps")).round(2).alias("SR (%) Δ"),
        ((pl.col("SR (%)") / pl.when(pl.col("_ps") == 0).then(None).otherwise(pl.col("_ps")) - 1) * 100).round(2)
        .alias("SR (%) % Change"),
    ])
    return d.sort(seg + ["_pi"]).drop(["_pi", "_pv", "_ps"])


def build_tables(cur: pl.DataFrame, tcol: str | None, report_type: str, per_merchant: bool = True) -> dict[str, pd.DataFrame]:
    specs = sheet_specs(cur, tcol, report_type)
    lead = ["merchantid"] if per_merchant else []
    finest = [c for c in FINEST_COLS if c in cur.columns and (per_merchant or c != "merchantid")] + ([tcol] if tcol else [])
    bases: dict[int, pl.DataFrame] = {}
    out: dict[str, pd.DataFrame] = {}
    for sn, (cols, ds) in specs.items():
        if id(ds) not in bases:
            bases[id(ds)] = m_base(ds, finest or ["merchantid"])
        b = bases[id(ds)]
        key = lead + [c for c in cols if c]
        if b.is_empty():
            continue
        total = int(b.get_column("Volume").sum())
        g = rollup(b, key)
        mt = b.group_by("merchantid").agg(pl.col("Volume").sum().alias("_mt")) if per_merchant and b.get_column("merchantid").n_unique() > 1 else None
        res = _finalise(g, total, per_merchant and mt is not None, mt)
        if tcol and tcol in res.columns:
            if tcol in ("Week", "Month"):  # make partial periods visible
                days = ds.group_by(tcol).agg(pl.col("Day").n_unique().alias("Days in data"))
                res = res.join(days, on=tcol, how="left")
            res = res.with_columns(period_sort_key(tcol).alias("_k")).sort(lead + ["_k"]).drop("_k")
            if report_type in ("Weekly", "Monthly", "Daily", "Hourly"):
                res = period_deltas(res, cols, tcol)
        out[sn] = res.to_pandas()

    fail = cur.filter(pl.col("txstatus") != "SUCCESS")
    if fail.height:
        t = [tcol] if tcol else []
        for name, extra in [("Failures Analysis", ["paymentmode", "txmsg"]),
                            ("Failures (Paymode+Bank)", ["paymentmode", "bankname", "txmsg"]),
                            ("Failures (Paymode+PG)", ["paymentmode", "pg", "txmsg"]),
                            ("Failures by Category", ["paymentmode", "failure_category"]),
                            ("Failures by PG Error Code", ["paymentmode", "pg", "pgerrorcode"])]:
            keys = lead + t + extra
            if not all(c in fail.columns for c in keys):
                continue
            g = fail.group_by(keys).agg(pl.col("w").sum().alias("Volume"))
            g = (g.with_columns(period_sort_key(tcol).alias("_k")).sort(["_k", "Volume"], descending=[False, True]).drop("_k")
                 if tcol else g.sort("Volume", descending=True))
            out[name] = g.to_pandas()
    return out or {"No Data": pd.DataFrame([{"Info": "No data"}])}


def format_workbook(wb) -> None:
    for ws in wb.worksheets:
        if ws.max_row <= 1:
            continue
        headers = [c.value for c in ws[1]]
        vol_ltr = get_column_letter(headers.index("Volume") + 1) if "Volume" in headers else None
        for ci, hdr in enumerate(headers, 1):
            cl = get_column_letter(ci)
            rng = f"{cl}2:{cl}{ws.max_row}"
            if hdr in ("SR (%)", "SR without User Drops (%)") and vol_ltr:
                ws.conditional_formatting.add(rng, FormulaRule(formula=[f"AND({vol_ltr}2>=10,{cl}2<50)"], font=Font(color="FF0000")))
                ws.conditional_formatting.add(rng, FormulaRule(formula=[f"AND({vol_ltr}2>=10,{cl}2>90)"], font=Font(color="008000")))
            elif hdr == "Unsuccessful Count" and vol_ltr:
                ws.conditional_formatting.add(rng, FormulaRule(formula=[f"AND({vol_ltr}2>=10,{cl}2>=20,{cl}2>0.5*{vol_ltr}2)"],
                                                               font=Font(color="FF4500")))
            elif isinstance(hdr, str) and "Volume" in hdr and "%" in hdr and "Change" not in hdr:
                ws.conditional_formatting.add(rng, DataBarRule(start_type="num", start_value=0, end_type="num",
                                                               end_value=100, color="638EC6"))
        for col in ws.iter_cols():
            mx = max((len(str(c.value or "")) for c in col[:100]), default=8)
            ws.column_dimensions[col[0].column_letter].width = min(mx + 2, 50)


def write_workbook(tables: dict[str, pd.DataFrame], extra_first: dict[str, pd.DataFrame] | None = None) -> io.BytesIO:
    out = io.BytesIO()
    split_log = []
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        for sn, df_ in list((extra_first or {}).items()) + list(tables.items()):
            if len(df_) <= EXCEL_MAX_ROWS:
                df_.to_excel(writer, sheet_name=sn[:31], index=False)
                continue
            if "Volume" in df_.columns:
                df_ = df_.sort_values("Volume", ascending=False).reset_index(drop=True)
            parts = (len(df_) + EXCEL_MAX_ROWS - 1) // EXCEL_MAX_ROWS
            for i in range(parts):
                df_.iloc[i * EXCEL_MAX_ROWS:(i + 1) * EXCEL_MAX_ROWS].to_excel(
                    writer, sheet_name=f"{sn[:22]} ({i + 1} of {parts})", index=False)
            split_log.append({"Sheet (base name)": sn, "Total Rows": len(df_), "Split into N sheets": parts,
                              "Rows per sheet": EXCEL_MAX_ROWS})
        if split_log:
            pd.DataFrame(split_log).to_excel(writer, sheet_name="⚠ Split Sheet Index", index=False)
        format_workbook(writer.book)
    out.seek(0)
    return out


def build_report(cur: pl.DataFrame, report_type: str, per_merchant: bool = True) -> io.BytesIO:
    return write_workbook(build_tables(cur, REPORT_TYPES[report_type], report_type, per_merchant))
