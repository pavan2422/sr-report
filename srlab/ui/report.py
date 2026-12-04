"""Report Generator tab: same controls and workbooks as the original app, built by srlab.reports."""
from __future__ import annotations

import gc

import polars as pl
import streamlit as st

from ..constants import CARD_MODES
from ..metrics import vol
from ..reports.excel import build_tables, write_workbook

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _uniq(df, col):
    return sorted(str(x) for x in df.get_column(col).cast(pl.Utf8).drop_nulls().unique().to_list())


def render(df: pl.DataFrame):
    st.header("Generate Standard Excel Reports")
    c1, c2, c3 = st.columns(3)
    with c1:
        share_with_merchant = st.checkbox("Share with Merchant (Remove PG Data)", value=False)
    with c2:
        from ..data import day_grain
        hourly_ok = not day_grain(df)
        run_hourly = st.checkbox("Get Hourly SR Report", disabled=not hourly_ok,
                                 help=None if hourly_ok else "This file is day-level (question 23625), so no hours.")
    with c3:
        per_merchant = st.checkbox("Break down per merchant (MID)", value=True,
                                   help="Untick for platform-level sheets (e.g. SR by PG across all merchants).")

    df_display = df.drop([c for c in ("pg",) if c in df.columns]) if share_with_merchant else df
    if share_with_merchant:
        st.warning("PG data removed from reports.")

    hourly_df = None
    if run_hourly:
        mn, mx = df_display.get_column("Day").min(), df_display.get_column("Day").max()
        hr = st.date_input("Select Date for Hourly Report", [mn, mx], min_value=mn, max_value=mx)
        if len(hr) == 2:
            hourly_df = df_display.filter((pl.col("Day") >= hr[0]) & (pl.col("Day") <= hr[1]))

    with st.expander("Filter Data (Date, Merchant, Mode)", expanded=True):
        if st.checkbox("Filter by Date Range", value=False):
            mn, mx = df_display.get_column("Day").min(), df_display.get_column("Day").max()
            dr = st.date_input("Select Date Range", [mn, mx])
            if len(dr) == 2:
                df_display = df_display.filter((pl.col("Day") >= dr[0]) & (pl.col("Day") <= dr[1]))

        def both(expr):
            nonlocal df_display, hourly_df
            df_display = df_display.filter(expr)
            if hourly_df is not None:
                hourly_df = hourly_df.filter(expr)

        sel_merch = st.multiselect("Select Merchants", _uniq(df_display, "merchantid"), default=[])
        if sel_merch:
            both(pl.col("merchantid").cast(pl.Utf8).is_in(sel_merch))
        if "paymentmode" in df_display.columns:
            sel_modes = st.multiselect("Select Payment Modes", _uniq(df_display, "paymentmode"), default=[])
            if sel_modes:
                both(pl.col("paymentmode").cast(pl.Utf8).is_in(sel_modes))
                if any(m in sel_modes for m in CARD_MODES):
                    st.markdown("---")
                    st.subheader("💳 Card Filters")
                    not_card = ~pl.col("paymentmode").cast(pl.Utf8).is_in(list(CARD_MODES))
                    cats = _uniq(df_display, "card_category")
                    sc = st.multiselect("Select Card Category (Geo)", cats, default=[])
                    if sc:
                        both(pl.col("card_category").cast(pl.Utf8).is_in(sc) | not_card)
                    sct = st.multiselect("Select Card Network", _uniq(df_display, "cardtype"), default=[])
                    if sct:
                        both(pl.col("cardtype").cast(pl.Utf8).is_in(sct) | not_card)

    st.info(f"Ready to analyse **{vol(df_display):,}** transactions.")
    if st.button("🚀 Run Report Analysis", key="btn_rep"):
        configs = {"Overview": (None, df_display), "Daily": ("Day", df_display), "Weekly": ("Week", df_display),
                   "Monthly": ("Month", df_display)}
        if run_hourly and hourly_df is not None and hourly_df.height:
            configs["Hourly"] = ("Hour", hourly_df)
        results = {}
        prog = st.progress(0.0, text="Generating Excel files…")
        for i, (rt, (tcol, data)) in enumerate(configs.items()):
            results[rt] = write_workbook(build_tables(data, tcol, rt, per_merchant=per_merchant))
            prog.progress((i + 1) / len(configs), text=f"{rt} ready")
        st.session_state["report_results"] = results
        gc.collect()

    results = st.session_state.get("report_results")
    if results:
        st.markdown("### 📥 Download Reports")
        cols = st.columns(min(len(results), 5))
        for idx, rt in enumerate(results):
            with cols[idx % len(cols)]:
                st.download_button(f"⬇️ {rt}", data=results[rt], file_name=f"{rt}_SR.xlsx", mime=XLSX,
                                   key=f"dl_{rt}")
        st.success("✅ All reports ready!")
