"""Shared UI helpers: global filters, period pickers, formatting, charts."""
from __future__ import annotations

import datetime as dt

import plotly.graph_objects as go
import polars as pl
import streamlit as st

from ..constants import DIMENSIONS
from ..metrics import vol

DIM_OPTIONS = list(DIMENSIONS.keys())


def dim_label(d: str) -> str:
    return DIMENSIONS.get(d, d)


def available_dims(df: pl.DataFrame) -> list[str]:
    return [d for d in DIM_OPTIONS if d in df.columns and df.get_column(d).null_count() < df.height]


def _uniq(df: pl.DataFrame, col: str) -> list[str]:
    if col not in df.columns:
        return []
    return sorted(str(x) for x in df.get_column(col).cast(pl.Utf8).drop_nulls().unique().to_list())


def global_filters(df: pl.DataFrame, key: str = "gf") -> pl.DataFrame:
    """Sidebar filters applied to the analysis tabs (not to the classic report tab)."""
    with st.sidebar:
        st.markdown("### Filters")
        dmin, dmax = df.get_column("Day").min(), df.get_column("Day").max()
        rng = st.date_input("Date range", (dmin, dmax), min_value=dmin, max_value=dmax, key=f"{key}_dates")
        out = df
        if isinstance(rng, (list, tuple)) and len(rng) == 2:
            out = out.filter((pl.col("Day") >= rng[0]) & (pl.col("Day") <= rng[1]))
        for col, label in [("merchantid", "Merchants (MID)"), ("mode_family", "Mode family"),
                           ("paymentmode", "Payment mode"), ("pg", "Payment gateway"), ("bankname", "Bank")]:
            opts = _uniq(df, col)
            if len(opts) > 1:
                sel = st.multiselect(label, opts, key=f"{key}_{col}")
                if sel:
                    out = out.filter(pl.col(col).cast(pl.Utf8).is_in(sel))
        st.caption(f"{vol(out):,} transactions after filters")
    return out


PRESETS = ["Last day vs previous day", "Last day vs same day last week", "Last 7 days vs previous 7 days",
           "Custom"]


def period_picker(df: pl.DataFrame, key: str, exclude_partial: dt.date | None = None):
    """Return (cur_df, prev_df, cur_label, prev_label)."""
    days = sorted(df.get_column("Day").unique().to_list())
    if exclude_partial and exclude_partial in days and len(days) > 2:
        if st.checkbox(f"Exclude partial last day ({exclude_partial:%d %b})", value=True, key=f"{key}_xp"):
            days = [d for d in days if d != exclude_partial]
    if len(days) < 2:
        st.warning("Need at least two days of data to compare.")
        return None
    preset = st.radio("Compare", PRESETS, horizontal=True, key=f"{key}_preset")
    last = days[-1]
    if preset == "Last day vs previous day":
        c, p = (last, last), (days[-2], days[-2])
    elif preset == "Last day vs same day last week":
        wk = last - dt.timedelta(days=7)
        if wk not in days:
            st.warning("No data for the same day last week; showing previous day instead.")
            wk = days[-2]
        c, p = (last, last), (wk, wk)
    elif preset == "Last 7 days vs previous 7 days":
        c = (last - dt.timedelta(days=6), last)
        p = (last - dt.timedelta(days=13), last - dt.timedelta(days=7))
    else:
        c1, c2 = st.columns(2)
        with c1:
            cr = st.date_input("Current period", (last, last), min_value=days[0], max_value=days[-1], key=f"{key}_c")
        with c2:
            pr = st.date_input("Comparison period", (days[-2], days[-2]), min_value=days[0], max_value=days[-1],
                               key=f"{key}_p")
        if not (isinstance(cr, (list, tuple)) and len(cr) == 2 and isinstance(pr, (list, tuple)) and len(pr) == 2):
            return None
        c, p = tuple(cr), tuple(pr)
    cur = df.filter((pl.col("Day") >= c[0]) & (pl.col("Day") <= c[1]))
    prev = df.filter((pl.col("Day") >= p[0]) & (pl.col("Day") <= p[1]))
    fmt = lambda r: f"{r[0]:%d %b}" if r[0] == r[1] else f"{r[0]:%d %b}–{r[1]:%d %b}"
    return cur, prev, fmt(c), fmt(p)


def show_table(df: pl.DataFrame, height: int | None = None, key: str | None = None):
    if df is None or df.is_empty():
        st.info("Nothing to show.")
        return
    h = height if (height and df.height > 10) else "auto"
    st.dataframe(df.to_pandas(), hide_index=True, width="stretch", height=h, key=key)


def csv_button(df: pl.DataFrame, name: str, key: str):
    if df is not None and not df.is_empty():
        st.download_button("⬇️ CSV", df.write_csv().encode(), file_name=name, mime="text/csv", key=key)


def impact_waterfall(tab: pl.DataFrame, dim: str, total_delta: float, top: int = 12) -> go.Figure:
    """Waterfall of each segment's contribution (pp) to the overall SR change."""
    t = tab.with_columns(pl.col("Impact (pp)").abs().alias("_a")).sort("_a", descending=True)
    head = t.head(top)
    rest = t.tail(max(t.height - top, 0)).get_column("Impact (pp)").sum() if t.height > top else 0.0
    names = [str(x) for x in head.get_column(dim).to_list()] + (["Others"] if t.height > top else []) + ["Total"]
    vals = head.get_column("Impact (pp)").to_list() + ([rest] if t.height > top else []) + [total_delta]
    measure = ["relative"] * (len(vals) - 1) + ["total"]
    fig = go.Figure(go.Waterfall(x=names, y=vals, measure=measure, text=[f"{v:+.2f}" for v in vals],
                                 textposition="outside", decreasing={"marker": {"color": "#d1495b"}},
                                 increasing={"marker": {"color": "#2a9d8f"}}, totals={"marker": {"color": "#577590"}}))
    fig.update_layout(title=f"Contribution to SR change by {dim_label(dim).lower()} (pp)", height=380,
                      margin=dict(t=50, b=20, l=10, r=10), yaxis_title="pp of overall SR", showlegend=False)
    return fig


def trend_figure(series: pl.DataFrame, x: str, seg_col: str | None, title: str) -> go.Figure:
    """SR lines (one per segment) over time, with total volume bars on a secondary axis."""
    fig = go.Figure()
    v = series.group_by(x).agg(pl.col("Volume").sum()).sort(x)
    fig.add_bar(x=v.get_column(x).to_list(), y=v.get_column("Volume").to_list(), name="Volume",
                marker_color="rgba(120,160,200,0.35)", yaxis="y2")
    if seg_col:
        for seg in series.get_column(seg_col).unique().to_list():
            s = series.filter(pl.col(seg_col) == seg).sort(x)
            fig.add_scatter(x=s.get_column(x).to_list(), y=s.get_column("SR (%)").to_list(), mode="lines+markers",
                            name=str(seg))
    else:
        s = series.sort(x)
        fig.add_scatter(x=s.get_column(x).to_list(), y=s.get_column("SR (%)").to_list(), mode="lines+markers",
                        name="SR %", line=dict(width=3))
    fig.update_layout(title=title, height=420, hovermode="x unified", margin=dict(t=50, b=20, l=10, r=10),
                      yaxis=dict(title="SR %"), yaxis2=dict(title="Volume", overlaying="y", side="right", showgrid=False),
                      legend=dict(orientation="h", y=-0.15))
    return fig
