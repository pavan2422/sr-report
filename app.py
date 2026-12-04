"""SR Report Generator - Product Ops (v2).

Thin Streamlit shell; all logic lives in the `srlab` package:
  srlab/data.py           load + clean + enrich (with a data-quality report)
  srlab/metrics.py        SR metric definitions
  srlab/analysis/         compare (mix vs rate), drivers (drill-down, hotspots), anomaly, narrative
  srlab/reports/excel.py  the standard Overview/Daily/Weekly/Monthly/Hourly workbooks
  srlab/sources/metabase.py  direct pulls from Metabase (when running on the Cashfree network)
"""
from __future__ import annotations

import datetime as dt
import gc
import os

import polars as pl
import streamlit as st

from srlab.data import load, prepare
from srlab.metrics import vol
from srlab.ui import explore, investigate, merchant, report
from srlab.ui.common import global_filters

st.set_page_config(page_title="Payment SR Analysis", layout="wide")
st.title("SR Report Generator - Product Ops")

METABASE_LINK = ("https://metabase.cashfree.com/question/23625-sr-report-data?merchantid=&start_date=&end_date="
                 "&paymentmode=UPI&paymentmode=CREDIT_CARD&paymentmode=DEBIT_CARD&paymentmode=PREPAID_CARD"
                 "&paymentmode=NET_BANKING")
CLASSIC_MAX_ROWS = 600_000   # the classic pandas tabs were limited to ~60 MB files; same order of magnitude


# ---------------------------------------------------------------------------------------------- data sources
def _from_upload():
    files = st.sidebar.file_uploader("Upload CSV export(s)", type=["csv"], accept_multiple_files=True)
    st.sidebar.markdown(f"[Open the SR data question in Metabase]({METABASE_LINK})")
    if not files:
        return None
    key = tuple((f.name, f.size) for f in files)
    if st.session_state.get("data_key") != key:
        with st.spinner("Loading & preprocessing…"):
            from srlab.data import read_csv
            raws = [read_csv(f.getvalue()) for f in files]
            raw = pl.concat(raws, how="diagonal_relaxed") if len(raws) > 1 else raws[0]
            df, dq = prepare(raw)
            del raws, raw
            gc.collect()
        mb = sum(f.size for f in files) / 1024 / 1024
        st.session_state.update(data_key=key, df=df, dq=dq,
                                source_note=f"Uploaded {len(files)} file(s), {mb:.1f} MB.")
    return st.session_state["df"]


def _from_demo():
    st.sidebar.caption("Synthetic data with a planted incident: on the last full day, PG_BETA UPI collect "
                       "fails between 14:00 and 19:00, and card share rises. Use it to try every tab.")
    if st.session_state.get("data_key") != ("demo",):
        from srlab.demo import demo_bytes
        with st.spinner("Generating demo data…"):
            df, dq = load(demo_bytes())
        st.session_state.update(data_key=("demo",), df=df, dq=dq, source_note="Synthetic demo data.")
    return st.session_state["df"]


def _from_metabase():
    from srlab.sources import metabase as mb
    sb = st.sidebar
    sb.caption("Works when this app runs on your machine on the Cashfree network/VPN. "
               "Nothing is stored except a local cache of query results (~/.srlab_cache).")
    url = sb.text_input("Metabase URL", os.environ.get("METABASE_URL", mb.DEFAULT_URL))
    auth = sb.radio("Auth", ["Session ID", "API key"], horizontal=True)
    secret = sb.text_input(auth, os.environ.get("METABASE_SESSION" if auth == "Session ID" else "METABASE_API_KEY", ""),
                           type="password")
    today = dt.date.today()
    rng = sb.date_input("Dates", (today - dt.timedelta(days=7), today - dt.timedelta(days=1)), max_value=today)
    mids = sb.text_input("Merchant IDs (comma-separated, blank = all)")
    modes = sb.multiselect("Payment modes (blank = all)", ["UPI", "CREDIT_CARD", "DEBIT_CARD", "NET_BANKING",
                                                            "SBC_UPI", "SBC_UPI_PPI", "PREPAID_CARD", "CREDIT_CARD_EMI"])
    how = sb.radio("Pull", ["Aggregated (fast, any size)", "Row-level (saved question)"],
                   help="Aggregated groups in Redshift by hour × MID × mode × PG × bank × status × error. "
                        "Row-level uses question 23625 and is capped at 1,048,575 rows per day by Metabase.")
    if sb.button("Pull data", type="primary"):
        if not secret or not (isinstance(rng, (list, tuple)) and len(rng) == 2):
            sb.error("Enter credentials and a date range.")
            return st.session_state.get("df")
        if not mids.strip() and (rng[1] - rng[0]).days > 2:
            sb.warning("No MID filter: pulling all merchants. This can take a while.")
        try:
            client = mb.MetabaseClient(url, session_id=secret if auth == "Session ID" else None,
                                       api_key=secret if auth == "API key" else None)
            who = client.whoami()
            bar = st.progress(0.0, text="Querying Metabase…")
            mid_list = [m for m in mids.replace(" ", "").split(",") if m]
            fn = mb.pull_aggregated if how.startswith("Aggregated") else mb.pull_card_rows
            raw, log = fn(client, rng[0], rng[1], merchant_ids=mid_list, modes=modes,
                          progress=lambda f, t: bar.progress(f, text=t))
            bar.empty()
        except Exception as e:  # network / auth / query errors -> readable message
            sb.error(f"Metabase pull failed: {e}")
            return st.session_state.get("df")
        if raw.is_empty():
            sb.warning("Query returned no rows.")
            return st.session_state.get("df")
        df, dq = prepare(raw)
        note = (f"Metabase ({how.split(' ')[0].lower()}) as {who['email']}: {log.rows:,} rows, "
                f"{log.chunks} queries ({log.cached} cached, {log.splits} splits) in {log.seconds}s.")
        for m in log.messages:
            st.warning(m)
        st.session_state.update(data_key=("metabase", str(rng), mids, tuple(modes), how), df=df, dq=dq, source_note=note)
    return st.session_state.get("df") if str(st.session_state.get("data_key", "")).startswith("('metabase'") else None


# ---------------------------------------------------------------------------------------------- main
def main():
    st.sidebar.markdown("## Data source")
    src = st.sidebar.radio("Source", ["Upload CSV", "Metabase (on VPN)", "Demo (synthetic data)"],
                           label_visibility="collapsed")
    df = {"Upload CSV": _from_upload, "Metabase (on VPN)": _from_metabase,
          "Demo (synthetic data)": _from_demo}[src]()
    if df is None:
        st.info("👈 Upload a CSV export, or pull directly from Metabase when running on the Cashfree network.")
        return
    dq = st.session_state["dq"]
    if df.is_empty():
        st.error("No usable rows. " + " ".join(dq.warnings))
        return

    st.success(f"✅ {dq.transactions:,} transactions loaded"
               + (f" ({df.height:,} aggregated rows)" if dq.aggregated else "")
               + f" · {df.get_column('Day').min():%d %b %Y} → {df.get_column('Day').max():%d %b %Y}"
               + f" · RAM ≈ {df.estimated_size('mb'):.0f} MB")
    for w in dq.warnings:
        st.warning(w)

    fdf = global_filters(df)
    classic_ok = not dq.aggregated and df.height <= CLASSIC_MAX_ROWS
    names = ["📑 Merchant SR Report", "🔎 Investigate", "📈 Explore", "⚖️ Compare", "🚨 Anomalies", "📊 Report Generator",
             "🔍 Insights & RCA (classic)", "📝 Smart Summary (classic)", "🧪 Data quality"]
    tabs = st.tabs(names)
    with tabs[0]:
        merchant.render(fdf, dq)
    tabs = tabs[1:]
    with tabs[0]:
        investigate.render(fdf, dq.partial_last_day)
    with tabs[1]:
        explore.render_explore(fdf)
    with tabs[2]:
        explore.render_compare(fdf, dq.partial_last_day)
    with tabs[3]:
        explore.render_anomalies(fdf)
    with tabs[4]:
        report.render(df)
    for i, fn_name in [(5, "render_rca_tab"), (6, "render_summary_tab")]:
        with tabs[i]:
            if not classic_ok:
                st.info("Classic tabs need transaction-level data under "
                        f"{CLASSIC_MAX_ROWS:,} rows. Use 🔎 Investigate instead (works on any size).")
                continue
            from srlab.ui import classic
            pdf = st.session_state.get("_classic_pdf")
            if pdf is None or st.session_state.get("_classic_key") != st.session_state.get("data_key"):
                pdf = df.to_pandas()
                import pandas as pd
                pdf["Day"] = pd.to_datetime(pdf["Day"])
                st.session_state.update(_classic_pdf=pdf, _classic_key=st.session_state.get("data_key"))
            getattr(classic, fn_name)(pdf)
    with tabs[7]:
        explore.render_quality(df, dq, st.session_state.get("source_note", ""))


if __name__ == "__main__":
    main()
