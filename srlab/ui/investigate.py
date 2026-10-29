"""Investigate tab: automatic root-cause analysis of an SR change between two periods."""
from __future__ import annotations

import datetime as dt
import io

import pandas as pd
import polars as pl
import streamlit as st

from ..analysis.anomaly import detect, incidents
from ..analysis.compare import compare
from ..analysis.drivers import explain
from ..analysis.narrative import summarize_change
from ..constants import DRIVER_DIMENSIONS
from ..metrics import vol
from ..reports.excel import write_workbook
from .common import available_dims, dim_label, impact_waterfall, period_picker, show_table


def _metric_row(rep, cur, prev):
    gmv_c = cur.get_column("success_amount").sum()
    gmv_p = prev.get_column("success_amount").sum()
    m = st.columns(4)
    m[0].metric("SR", f"{rep.sr_curr:.2f}%", f"{rep.delta_pp:+.2f} pp")
    m[1].metric("Volume", f"{rep.vol_curr:,}", f"{rep.vol_curr - rep.vol_prev:+,}")
    m[2].metric("GMV", f"₹{gmv_c:,.0f}", f"{(gmv_c / gmv_p - 1) * 100:+.1f}%" if gmv_p else None)
    fails_c = cur.get_column("is_failed").sum() / max(vol(cur), 1) * 100
    fails_p = prev.get_column("is_failed").sum() / max(vol(prev), 1) * 100
    m[3].metric("Failure rate", f"{fails_c:.2f}%", f"{fails_c - fails_p:+.2f} pp", delta_color="inverse")


def render(df: pl.DataFrame, partial_day: dt.date | None):
    st.header("🔎 Investigate an SR change")
    st.caption("Splits the SR change into traffic-mix vs performance effects, drills down automatically to where "
               "it happened, finds hotspots across pairs of dimensions, and flags hour-level incidents.")
    picked = period_picker(df, "inv", exclude_partial=partial_day)
    if not picked:
        return
    cur, prev, cl, pl_ = picked
    dims_all = available_dims(df)
    with st.expander("Settings", expanded=False):
        dims = st.multiselect("Dimensions to search", dims_all,
                              default=[d for d in DRIVER_DIMENSIONS if d in dims_all], format_func=dim_label)
        c1, c2, c3 = st.columns(3)
        min_vol = c1.number_input("Min volume per segment", 10, 100000, 50, step=10)
        depth = c2.slider("Max drill-down depth", 1, 6, 4)
        inc_dims = c3.multiselect("Incident detection by", dims_all, default=[d for d in ["pg", "sub_category"] if d in dims_all],
                                  format_func=dim_label, max_selections=3)
    if not st.button("Run investigation", type="primary", key="inv_run"):
        st.info(f"Ready: **{cl}** ({vol(cur):,} txns) vs **{pl_}** ({vol(prev):,} txns).")
        return

    with st.spinner("Analysing…"):
        rep = explain(cur, prev, dims=dims, max_depth=depth, min_volume=min_vol)
        start = dt.datetime.combine(cur.get_column("Day").min(), dt.time())
        hist = df.filter(pl.col("Day") <= cur.get_column("Day").max())
        inc = incidents(detect(hist, inc_dims, grain="hour", min_volume=min(min_vol, 30), since=start), inc_dims)
        text = summarize_change(rep, cur, prev, cl, pl_, inc)
    st.session_state["inv_last"] = {"rep": rep, "text": text, "inc": inc, "labels": (cl, pl_)}

    if rep.sr_curr is None:
        st.error("Not enough data in one of the periods.")
        return
    _metric_row(rep, cur, prev)
    st.markdown(text)

    t1, t2, t3, t4, t5 = st.tabs(["Drill-down & hotspots", "By dimension", "Outcomes & errors", "Incidents", "Volume"])
    with t1:
        if rep.path:
            show_table(pl.DataFrame([{
                "Step": i + 1, "Dimension": dim_label(s.dimension), "Segment": s.segment, "Vol prev": s.vol_prev,
                "Vol curr": s.vol_curr, "SR prev %": s.sr_prev, "SR curr %": s.sr_curr,
                "Impact on overall SR (pp)": round(s.impact_overall_pp, 3),
                "Share of change %": round(s.share_of_change * 100, 1), "p-value": s.p_value}
                for i, s in enumerate(rep.path)]))
        st.markdown("**Hotspots** — single segments and pairs, ranked by impact on overall SR")
        show_table(rep.hotspots)
        if rep.dimension_table is not None and not rep.dimension_table.is_empty():
            with st.expander("How well each dimension explains the change"):
                show_table(rep.dimension_table.with_columns(pl.col("dimension").map_elements(dim_label, return_dtype=pl.Utf8)))
    with t2:
        if rep.top_segments:
            d = st.selectbox("Dimension", list(rep.top_segments.keys()), format_func=dim_label, key="inv_dim")
            tab = rep.top_segments[d]
            st.plotly_chart(impact_waterfall(tab, d, rep.delta_pp), width="stretch")
            show_table(tab)
    with t3:
        st.markdown("**Outcome mix** (share of all attempts)")
        show_table(rep.failure_shift)
        for col in ["pgerrorcode", "cferrordescription", "txmsg"]:
            if col in cur.columns and cur.get_column(col).null_count() < cur.height:
                st.markdown(f"**{dim_label(col)} — biggest movers**")
                show_table(compare(cur.filter(pl.col("txstatus") != "SUCCESS"), prev.filter(pl.col("txstatus") != "SUCCESS"),
                                   [col]).sort("Vol Δ", descending=True).head(15)
                           .select(col, "Vol prev", "Vol curr", "Vol Δ", "Vol Δ %"))
                break
    with t4:
        if inc is None or inc.is_empty():
            st.success("No hour-level incidents detected for the selected breakdown.")
        else:
            show_table(inc)
    with t5:
        show_table(rep.volume_drivers)

    st.download_button("⬇️ Download investigation (Excel)", _export(rep, text, inc, cl, pl_),
                       file_name=f"SR_investigation_{cl}_vs_{pl_}.xlsx".replace(" ", "_"),
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="inv_dl")
    st.download_button("⬇️ Download summary (Markdown)", text.encode(), file_name="SR_investigation.md", key="inv_md")


def _export(rep, text, inc, cl, pl_) -> io.BytesIO:
    sheets = {"Summary": pd.DataFrame({"Summary": text.replace("**", "").split("\n")})}
    if rep.path:
        sheets["Drill-down"] = pd.DataFrame([s.__dict__ for s in rep.path])
    for name, t in [("Hotspots", rep.hotspots), ("Dimension scores", rep.dimension_table),
                    ("Outcome shift", rep.failure_shift), ("Volume drivers", rep.volume_drivers), ("Incidents", inc)]:
        if t is not None and not t.is_empty():
            sheets[name] = t.to_pandas()
    for d, t in rep.top_segments.items():
        sheets[f"By {d}"[:31]] = t.to_pandas()
    return write_workbook(sheets)
