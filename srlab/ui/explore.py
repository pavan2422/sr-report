"""Explore, Compare, Anomalies and Data Quality tabs."""
from __future__ import annotations

import datetime as dt

import plotly.graph_objects as go
import polars as pl
import streamlit as st

from ..analysis.anomaly import detect, incidents, series
from ..analysis.compare import compare, totals
from ..data import DataQuality
from ..metrics import summarize, vol, with_rates, base
from .common import (available_dims, csv_button, dim_label, impact_waterfall, period_picker, show_table,
                     trend_figure)

GRAINS = {"Day": "Day", "Hour": "Hour", "Week": "Week", "Month": "Month", "Hour of day": "hour_of_day"}


# ---------------------------------------------------------------------------------------------- Explore
def render_explore(df: pl.DataFrame):
    st.header("📈 Explore")
    dims_all = available_dims(df)
    c1, c2, c3 = st.columns([3, 1, 1])
    dims = c1.multiselect("Break down by (up to 3)", dims_all, default=["mode_family"] if "mode_family" in dims_all else [],
                          max_selections=3, format_func=dim_label, key="ex_dims")
    grain = c2.selectbox("Trend grain", list(GRAINS), key="ex_grain")
    min_vol = c3.number_input("Min volume", 0, 10_000_000, 100, step=50, key="ex_min")

    tab = summarize(df, dims, min_volume=min_vol)
    st.markdown(f"**{vol(df):,} transactions** · SR {totals(df)['SR'] or 0:.2f}%")
    show_table(tab, height=320)
    csv_button(tab, "sr_breakdown.csv", "ex_csv")

    tcol = GRAINS[grain]
    seg = dims[0] if dims else None
    if seg:
        top = tab.head(8).get_column(seg).cast(pl.Utf8).to_list()
        top_n = st.slider("Segments in chart", 1, 15, min(6, len(top)) or 1, key="ex_topn")
        top = tab.head(top_n).get_column(seg).cast(pl.Utf8).to_list()
        sub = df.filter(pl.col(seg).cast(pl.Utf8).is_in(top))
        s = with_rates(base(sub, [tcol, seg])).with_columns(pl.col(seg).cast(pl.Utf8))
    else:
        s = with_rates(base(df, [tcol]))
    if tcol == "Week":
        s = s.with_columns(pl.col("Week").cast(pl.Utf8).str.slice(0, 10).str.to_date("%d-%m-%Y").alias("Week"))
    elif tcol in ("Hour", "Month"):
        s = s.with_columns(pl.col(tcol).cast(pl.Utf8))
    st.plotly_chart(trend_figure(s.filter(pl.col("Volume") >= max(1, min_vol // 10)), tcol, seg,
                                 f"SR by {grain.lower()}" + (f" — {dim_label(seg)}" if seg else "")), width="stretch")

    with st.expander("Heatmap: SR by hour of day × day"):
        hdim = st.selectbox("Optional: one segment only", ["(all)"] + dims_all, format_func=lambda d: d if d == "(all)" else dim_label(d), key="ex_hm_dim")
        hsub = df
        if hdim != "(all)":
            val = st.selectbox("Value", tab.get_column(hdim).cast(pl.Utf8).to_list() if hdim in tab.columns else
                               sorted(df.get_column(hdim).cast(pl.Utf8).drop_nulls().unique().to_list()), key="ex_hm_val")
            hsub = df.filter(pl.col(hdim).cast(pl.Utf8) == val)
        h = with_rates(base(hsub, ["Day", "hour_of_day"])).sort(["Day", "hour_of_day"])
        if not h.is_empty():
            piv = h.pivot(values="SR (%)", index="hour_of_day", on="Day").sort("hour_of_day")
            days = [c for c in piv.columns if c != "hour_of_day"]
            fig = go.Figure(go.Heatmap(z=piv.select(days).to_numpy(), x=days, y=piv.get_column("hour_of_day").to_list(),
                                       colorscale="RdYlGn", colorbar=dict(title="SR %"),
                                       hovertemplate="%{x} %{y}:00<br>SR %{z:.1f}%<extra></extra>"))
            fig.update_layout(height=520, yaxis=dict(title="Hour of day", autorange="reversed"), margin=dict(t=20, b=20))
            st.plotly_chart(fig, width="stretch")


# ---------------------------------------------------------------------------------------------- Compare
def render_compare(df: pl.DataFrame, partial_day: dt.date | None):
    st.header("⚖️ Compare periods")
    picked = period_picker(df, "cmp", exclude_partial=partial_day)
    if not picked:
        return
    cur, prev, cl, pl_ = picked
    dims_all = available_dims(df)
    c1, c2 = st.columns([3, 1])
    dims = c1.multiselect("Compare by", dims_all, default=["pg"] if "pg" in dims_all else dims_all[:1],
                          max_selections=3, format_func=dim_label, key="cmp_dims")
    min_vol = c2.number_input("Min volume", 0, 1_000_000, 50, step=10, key="cmp_min")
    tc, tp = totals(cur), totals(prev)
    if tc["SR"] is None or tp["SR"] is None:
        st.warning("One of the periods has no data.")
        return
    m = st.columns(3)
    m[0].metric(f"SR {cl}", f"{tc['SR']:.2f}%", f"{tc['SR'] - tp['SR']:+.2f} pp vs {pl_}")
    m[1].metric("Volume", f"{tc['Volume']:,}", f"{tc['Volume'] - tp['Volume']:+,}")
    m[2].metric("GMV", f"₹{tc['GMV']:,.0f}", f"{tc['GMV'] - tp['GMV']:+,.0f}")
    if not dims:
        return
    tab = compare(cur, prev, dims, min_volume=min_vol)
    view = tab.filter((pl.col("Vol curr") >= min_vol) | (pl.col("Vol prev") >= min_vol))
    only_sig = st.checkbox("Only statistically significant changes", key="cmp_sig")
    if only_sig:
        view = view.filter(pl.col("Significant"))
    if len(dims) == 1:
        st.plotly_chart(impact_waterfall(tab, dims[0], tc["SR"] - tp["SR"]), width="stretch")
    st.caption("Impact (pp) = how much each segment moved the overall SR; Mix = traffic shifting toward/away from "
               "it; Rate = its own SR changing. Impacts add up to the total change.")
    show_table(view, height=420)
    csv_button(view, f"compare_{cl}_vs_{pl_}.csv".replace(" ", "_"), "cmp_csv")


# ---------------------------------------------------------------------------------------------- Anomalies
def render_anomalies(df: pl.DataFrame):
    st.header("🚨 Anomalies & incidents")
    st.caption("Each hour (or day) is compared with the same hour on the previous N days. Flags SR drops that are "
               "both large and statistically far outside normal, and volume collapses/spikes.")
    dims_all = available_dims(df)
    c = st.columns(5)
    dims = c[0].multiselect("Segment by", dims_all, default=[d for d in ["pg", "sub_category"] if d in dims_all],
                            max_selections=3, format_func=dim_label, key="an_dims")
    grain = c[1].selectbox("Grain", ["hour", "day"], key="an_grain")
    lookback = c[2].number_input("Lookback days", 3, 28, 7, key="an_lb")
    min_drop = c[3].number_input("Min SR drop (pp)", 1.0, 50.0, 5.0, key="an_drop")
    min_vol = c[4].number_input("Min volume", 5, 100000, 30, key="an_vol")
    days = sorted(df.get_column("Day").unique().to_list())
    since_day = st.select_slider("Report anomalies from", options=days, value=days[max(0, len(days) - 3)], key="an_since")
    since = dt.datetime.combine(since_day, dt.time())
    a = detect(df, dims, grain=grain, lookback=lookback, min_volume=min_vol, min_drop_pp=min_drop, since=since)
    inc = incidents(a, dims, grain=grain)
    st.markdown(f"**{0 if inc.is_empty() else inc.height} SR incidents**, "
                f"{int(a.get_column('vol_anomaly').sum()) if not a.is_empty() else 0} volume anomalies")
    show_table(inc)
    if not a.is_empty():
        with st.expander("All anomalous buckets"):
            show_table(a)
    if not inc.is_empty():
        st.markdown("**Inspect a segment**")
        labels = [" × ".join(str(r[d]) for d in dims) or "All" for r in inc.iter_rows(named=True)]
        pick = st.selectbox("Incident", range(len(labels)), format_func=lambda i: labels[i], key="an_pick")
        r = inc.row(pick, named=True)
        sub = df
        for d in dims:
            sub = sub.filter(pl.col(d).cast(pl.Utf8).fill_null("(blank)") == r[d])
        s = series(sub, [], grain).with_columns((pl.col("succ") / pl.col("vol") * 100).alias("SR %"))
        fig = go.Figure()
        fig.add_bar(x=s["bucket"].to_list(), y=s["vol"].to_list(), name="Volume", yaxis="y2", marker_color="rgba(120,160,200,0.35)")
        fig.add_scatter(x=s["bucket"].to_list(), y=s["SR %"].to_list(), name="SR %", mode="lines")
        fig.add_vrect(x0=r["Start"], x1=r["End"], fillcolor="red", opacity=0.12, line_width=0)
        fig.update_layout(height=380, yaxis=dict(title="SR %"), yaxis2=dict(overlaying="y", side="right", showgrid=False),
                          margin=dict(t=20, b=20), hovermode="x unified")
        st.plotly_chart(fig, width="stretch")


# ---------------------------------------------------------------------------------------------- Quality
def render_quality(df: pl.DataFrame, dq: DataQuality, source_note: str):
    st.header("🧪 Data quality")
    st.caption(source_note)
    c = st.columns(4)
    c[0].metric("Rows read", f"{dq.rows_read:,}")
    c[1].metric("Transactions", f"{dq.transactions:,}")
    c[2].metric("Excluded rows", f"{dq.unparsed_time_rows + dq.duplicate_txn_rows:,}")
    c[3].metric("Days", f"{df.get_column('Day').n_unique() if df.height else 0}")
    for w in dq.warnings:
        st.warning(w)
    if not dq.warnings:
        st.success("No data-quality issues detected.")
    if dq.null_share:
        st.markdown("**Missing values (% of rows)**")
        st.dataframe([dq.null_share], hide_index=True)
    st.markdown("**Daily volume** — gaps or dips here usually mean an incomplete export")
    daily = with_rates(base(df, ["Day"])).sort("Day")
    fig = go.Figure(go.Bar(x=daily["Day"].to_list(), y=daily["Volume"].to_list()))
    fig.update_layout(height=260, margin=dict(t=10, b=10))
    st.plotly_chart(fig, width="stretch")
    st.markdown("**Status mix**")
    show_table(summarize(df, ["txstatus"]).select("txstatus", "Volume", "% of Volume"))
    if "failure_category" in df.columns:
        unc = df.filter(pl.col("failure_category") == "UNCLASSIFIED")
        st.markdown(f"**Unclassified failures** ({vol(unc):,}) — extend `srlab/taxonomy.py` RULES to classify these")
        cols = [c for c in ["pgerrorcode", "cferrordescription", "txmsg"] if c in unc.columns]
        if cols and unc.height:
            show_table(unc.group_by(cols).agg(pl.col("w").sum().alias("Volume")).sort("Volume", descending=True).head(30))
