"""Merchant SR Report tab: one click -> the standard merchant workbook (same layout for every mode)."""
from __future__ import annotations

import polars as pl
import streamlit as st

from ..reports.merchant_report import MODES, build_merchant_report, report_mode_expr

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def render(df: pl.DataFrame, dq):
    st.header("Merchant SR Report")
    st.caption("Summary + one sheet per mode (UPI, Credit Card, Debit Card, Prepaid Card, Net Banking): what the data says, "
               "where attempts are lost, flow / app or network / card origin, PG-wise SR, bank SR, amount bands, failure analysis "
               "and trends. Plus card failure details and an MCC Avg SR sheet. The explanations are worked out from the upload; keep "
               "all dates selected to include the MCC failure and bank comparison.")
    peers = getattr(dq, "mcc_peers", None)
    if peers is None:
        st.warning("This file has no MCC benchmark rows, so the MCC Avg SR sheet will be empty. Download question "
                   "23625 again (new version) to get it.")
    c1, c2, c3 = st.columns([2, 1, 1])
    name = c1.text_input("Merchant name (for the title)", "")
    hide_pg = c2.checkbox("Share with merchant (hide PG)", value=False)
    mids = sorted(str(x) for x in df.get_column("merchantid").cast(pl.Utf8).unique().to_list())
    sel = c3.multiselect("MIDs (blank = all)", mids, default=[])
    mn, mx = df.get_column("Day").min(), df.get_column("Day").max()
    dr = st.date_input("Dates", [mn, mx], min_value=mn, max_value=mx, key="mr_dates")

    d = df
    if sel:
        d = d.filter(pl.col("merchantid").cast(pl.Utf8).is_in(sel))
    if isinstance(dr, (list, tuple)) and len(dr) == 2:
        d = d.filter((pl.col("Day") >= dr[0]) & (pl.col("Day") <= dr[1]))
    p, mcc = peers, getattr(dq, "mcc", "")
    if p is not None and "mcc" in d.columns:
        mccs = [str(x) for x in d.get_column("mcc").drop_nulls().unique().to_list()]
        mcc = ", ".join(sorted(mccs))
        p = p.filter(pl.col("mcc").cast(pl.Utf8).is_in(mccs))
        if isinstance(dr, (list, tuple)) and len(dr) == 2:
            p = p.filter((pl.col("Day") >= dr[0]) & (pl.col("Day") <= dr[1]))
        if len(mccs) > 1:
            st.info(f"Selected MIDs span {len(mccs)} MCCs ({mcc}); the MCC average mixes them. "
                    "Pick MIDs of one MCC for a clean comparison.")
    modes = d.select(report_mode_expr().alias("m")).get_column("m").unique().to_list()
    st.write("Modes in data: " + ", ".join(m for m in MODES if m in modes))
    if st.button("📑 Build merchant report", type="primary", key="mr_build"):
        if d.is_empty():
            st.error("No rows for this selection.")
            return
        with st.spinner("Building…"):
            # the peer failure / issuer / amount summaries cover the whole download, so use them only for all dates, one MCC
            full = isinstance(dr, (list, tuple)) and len(dr) == 2 and (dr[0], dr[1]) == (mn, mx) and "," not in mcc
            st.session_state["mr_file"] = build_merchant_report(
                d, p, mcc, hide_pg=hide_pg, merchant_name=name.strip(), extra=dq.peer_extra if full else None)
    if st.session_state.get("mr_file"):
        fname = f"SR_report_{(name.strip() or 'merchant').replace(' ', '_')}_{dr[0]:%d%b}-{dr[-1]:%d%b%Y}.xlsx"
        st.download_button("⬇️ Download merchant report", st.session_state["mr_file"], file_name=fname, mime=XLSX)
