"""Classic Insights & RCA and Smart Summary tabs, moved unchanged from the original app.py.

Kept so existing workflows keep working. They need transaction-level data (one row per txn);
the new Investigate tab covers the same questions with the srlab engine and works on any size.
"""
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from ..constants import CARD_MODES

# ---------------------------------------------------------------------------
# SMALL FILE PANDAS TABS 
# ---------------------------------------------------------------------------
def _decat(df: pd.DataFrame, cols) -> pd.DataFrame:
    df = df.copy(deep=False)
    for c in cols:
        if c in df.columns and hasattr(df[c], "cat"):
            df[c] = df[c].astype(str)
    return df

def compare_periods(curr_df: pd.DataFrame, prev_df: pd.DataFrame, group_cols) -> pd.DataFrame:
    if isinstance(group_cols, str): group_cols = [group_cols]
    curr_df = _decat(curr_df, group_cols)
    prev_df = _decat(prev_df, group_cols)

    sc = (curr_df.groupby(group_cols, observed=True)["is_success"]
          .agg(["count","sum"]).reset_index()
          .rename(columns={"count":"Vol_curr","sum":"Succ_curr"}))
    sp = (prev_df.groupby(group_cols, observed=True)["is_success"]
          .agg(["count","sum"]).reset_index()
          .rename(columns={"count":"Vol_prev","sum":"Succ_prev"}))

    merged = pd.merge(sc, sp, on=group_cols, how="outer")
    num_cols = ["Vol_curr","Succ_curr","Vol_prev","Succ_prev"]
    merged[num_cols] = merged[num_cols].fillna(0)
    merged["SR_curr"]   = merged["Succ_curr"] / merged["Vol_curr"].replace(0,1) * 100
    merged["SR_prev"]   = merged["Succ_prev"] / merged["Vol_prev"].replace(0,1) * 100
    merged["SR_Delta"]  = merged["SR_curr"] - merged["SR_prev"]
    merged["Vol_Delta"] = merged["Vol_curr"] - merged["Vol_prev"]
    return merged.sort_values("SR_Delta")

def get_failure_spike(curr_df: pd.DataFrame, prev_df: pd.DataFrame, group_cols, mode_group: str) -> pd.DataFrame:
    curr_df = _decat(curr_df, group_cols)
    prev_df = _decat(prev_df, group_cols)

    c_err = curr_df[curr_df["txstatus"] != "SUCCESS"].groupby(group_cols, observed=True).size().reset_index(name="curr_count")
    p_err = prev_df[prev_df["txstatus"] != "SUCCESS"].groupby(group_cols, observed=True).size().reset_index(name="prev_count")

    merged = pd.merge(c_err, p_err, on=group_cols, how="outer")
    merged[["curr_count","prev_count"]] = merged[["curr_count","prev_count"]].fillna(0)
    merged["spike"] = merged["curr_count"] - merged["prev_count"]

    total_inc = (len(curr_df[curr_df["txstatus"] != "SUCCESS"]) - len(prev_df[prev_df["txstatus"] != "SUCCESS"]))
    merged["contribution"] = (merged["spike"] / total_inc * 100) if total_inc > 0 else 0.0

    drill = {"UPI": "sub_category", "CARDS": "cardtype", "NET_BANKING": "bankname"}.get(mode_group)
    if drill:
        fails_c = curr_df[curr_df["txstatus"] != "SUCCESS"]
        ctx = []
        for reason in merged["txmsg"]:
            sub = fails_c[fails_c["txmsg"] == reason]
            if not sub.empty and drill in sub.columns:
                top = sub[drill].value_counts().head(3)
                ctx.append(" | ".join(f"{k}: {v}" for k, v in top.items()))
            else:
                ctx.append("N/A")
        merged["Context"] = ctx
    else:
        merged["Context"] = "N/A"

    return merged.sort_values("spike", ascending=False)

def color_delta(val):
    if val < 0:   return "color: #ff4b4b"
    elif val > 0: return "color: #09ab3b"
    return "color: white"

def generate_day_summary(curr_df: pd.DataFrame, prev_df: pd.DataFrame) -> str:
    if curr_df.empty: return "No data."
    cv = len(curr_df); pv = len(prev_df)
    csr  = curr_df["is_success"].sum() / cv * 100 if cv else 0
    psr  = prev_df["is_success"].sum() / pv * 100 if pv else 0
    diff = csr - psr
    if diff >= -0.5:
        return "✅ Performance is stable."
    ud_inc   = int(curr_df["is_userdrop"].sum()) - int(prev_df["is_userdrop"].sum())
    fail_inc = int(curr_df["is_failed"].sum())   - int(prev_df["is_failed"].sum())
    reason   = "User Drops" if ud_inc > fail_inc else "Technical Failures"
    mc = curr_df[curr_df["txstatus"] != "SUCCESS"]["paymentmode"].value_counts()
    top_mode = mc.index[0] if not mc.empty else "Unknown"
    return f"📉 SR dropped by {abs(diff):.1f}% due to increased **{reason}** in **{top_mode}**."

def render_metric_tab(curr_df, prev_df, metric_col, title):
    c_cnt = int(curr_df[metric_col].sum()); p_cnt = int(prev_df[metric_col].sum())
    diff  = c_cnt - p_cnt
    cv = len(curr_df); pv = len(prev_df)
    c_pct = c_cnt / cv * 100 if cv else 0
    p_pct = p_cnt / pv * 100 if pv else 0
    pct_d = c_pct - p_pct

    st.markdown(f'**{title}: {c_pct:.1f}% ({pct_d:+.1f}%) {"📈" if pct_d > 0 else "📉"}**')
    if diff <= 0 and pct_d <= 0:
        st.caption(f"No increase in {title}. (Count: {p_cnt} → {c_cnt})")
        return
    st.markdown("---")

    for lbl, exact, lst, dcol in [
        ("UPI",         "UPI",         None,       "upi_handle"),
        ("CARDS",       None,          CARD_MODES, "cardtype"),
        ("NET_BANKING", "NET_BANKING", None,       "bankname"),
    ]:
        mc = curr_df[curr_df["paymentmode"] == exact] if exact else curr_df[curr_df["paymentmode"].isin(lst)]
        mp = prev_df[prev_df["paymentmode"] == exact] if exact else prev_df[prev_df["paymentmode"].isin(lst)]
        if mc.empty: continue
        mc_cnt = int(mc[metric_col].sum()); mp_cnt = int(mp[metric_col].sum())
        md = mc_cnt - mp_cnt
        if md <= 0: continue
        mc_vol = len(mc); mp_vol = len(mp)
        mc_r = mc_cnt / mc_vol * 100 if mc_vol else 0
        mp_r = mp_cnt / mp_vol * 100 if mp_vol else 0

        c1, c2 = st.columns([1.5, 2])
        with c1:
            st.markdown(f"**{lbl}**")
            st.write(f"Count: {mp_cnt} → {mc_cnt} (+{md})")
            st.caption(f"Rate: {mp_r:.1f}% → {mc_r:.1f}% ({mc_r - mp_r:+.1f}%)")
        with c2:
            if dcol in mc.columns:
                mc2 = _decat(mc[mc[metric_col] == 1], [dcol]); mp2 = _decat(mp[mp[metric_col] == 1], [dcol])
                gc_ = mc2.groupby(dcol, observed=True).size().reset_index(name="Curr")
                gp_ = mp2.groupby(dcol, observed=True).size().reset_index(name="Prev")
                m2  = pd.merge(gc_, gp_, on=dcol, how="outer")
                m2[["Curr","Prev"]] = m2[["Curr","Prev"]].fillna(0)
                m2["Inc"]      = m2["Curr"] - m2["Prev"]
                m2["% Impact"] = (m2["Curr"] / mc_vol * 100).round(2)
                top = m2.sort_values("Inc", ascending=False).head(3)
                if not top.empty and top.iloc[0]["Inc"] > 0:
                    st.dataframe(
                        top.style.format({"Curr":"{:.0f}","Prev":"{:.0f}","Inc":"{:.0f}","% Impact":"{:.2f}%"}),
                        hide_index=True, use_container_width=True)

def render_rca_tab(df: pd.DataFrame):
    st.header("📉 Automated Root Cause Analysis")
    rc1, rc2 = st.columns(2)
    with rc1: sel_days  = st.slider("Comparison Period (Last X Days)", 1, 30, 7)
    with rc2:
        rca_merch = sorted(str(x) for x in df["merchantid"].unique() if pd.notna(x))
        sel_rca_m = st.multiselect("Filter Merchant (RCA)", rca_merch, default=[])

    rca_df  = df[df["merchantid"].astype(str).isin(sel_rca_m)] if sel_rca_m else df
    max_d   = pd.to_datetime(rca_df["Day"].max())
    c_start = max_d   - pd.Timedelta(days=sel_days - 1)
    p_start = c_start - pd.Timedelta(days=sel_days)
    p_end   = c_start - pd.Timedelta(days=1)
    
    st.caption(f"**Current:** {c_start.strftime('%Y-%m-%d')} → {max_d.strftime('%Y-%m-%d')} | **Previous:** {p_start.strftime('%Y-%m-%d')} → {p_end.strftime('%Y-%m-%d')}")

    curr_df = rca_df[(rca_df["Day"] >= c_start) & (rca_df["Day"] <= max_d)]
    prev_df = rca_df[(rca_df["Day"] >= p_start) & (rca_df["Day"] <= p_end)]

    if curr_df.empty or prev_df.empty:
        st.error("Not enough data for the selected range / merchant.")
        return

    cv = len(curr_df); pv = len(prev_df)
    csr  = curr_df["is_success"].sum() / cv * 100 if cv else 0
    psr  = prev_df["is_success"].sum() / pv * 100 if pv else 0
    cgmv = float(curr_df.loc[curr_df["txstatus"]=="SUCCESS","amount"].sum())
    pgmv = float(prev_df.loc[prev_df["txstatus"]=="SUCCESS","amount"].sum())

    m1,m2,m3,m4,m5,m6 = st.columns(6)
    m1.metric("Curr SR",  f"{csr:.2f}%")
    m2.metric("Prev SR",  f"{psr:.2f}%",   f"{csr-psr:.2f}%")
    m3.metric("Curr Vol", f"{cv:,}")
    m4.metric("Prev Vol", f"{pv:,}",        f"{cv-pv:,}")
    m5.metric("Curr GMV", f"₹{cgmv:,.0f}")
    m6.metric("Prev GMV", f"₹{pgmv:,.0f}", f"{cgmv-pgmv:,.0f}")
    st.markdown("---")

    for mode_grp, exact, lst in [("UPI","UPI",None),("CARDS",None,CARD_MODES),("NET_BANKING","NET_BANKING",None)]:
        mc = curr_df[curr_df["paymentmode"]==exact] if exact else curr_df[curr_df["paymentmode"].isin(lst)]
        mp = prev_df[prev_df["paymentmode"]==exact] if exact else prev_df[prev_df["paymentmode"].isin(lst)]

        with st.expander(f"Analysis: {mode_grp}", expanded=(mode_grp=="UPI")):
            if mc.empty:
                st.info("No data for this mode.")
                continue

            sm = compare_periods(mc, mp, "sub_category")
            ws = sm.sort_values("SR_Delta").head(1)

            col_a, col_b = st.columns([1, 1])
            with col_a:
                st.write("**Sub-Category Performance**")
                st.dataframe(
                    sm[["sub_category","SR_curr","SR_prev","SR_Delta","Vol_curr","Vol_prev","Vol_Delta"]]
                    .style.format({"SR_curr":"{:.2f}%","SR_prev":"{:.2f}%","SR_Delta":"{:.2f}%","Vol_curr":"{:.0f}","Vol_prev":"{:.0f}","Vol_Delta":"{:.0f}"})
                    .map(color_delta, subset=["SR_Delta","Vol_Delta"]),
                    use_container_width=True, hide_index=True)

                if not ws.empty and ws["SR_Delta"].values[0] < -1:
                    st.error(f"🚨 **Issue in {ws['sub_category'].values[0]}** (Dropped {ws['SR_Delta'].values[0]:.2f}%)")
                else:
                    st.success("✅ No major sub-category drop.")

                if mode_grp == "UPI" and "upi_handle" in mc.columns:
                    st.markdown("##### 🔍 UPI Handle Breakdown")
                    hs = compare_periods(mc, mp, "upi_handle").sort_values("Vol_Delta")
                    st.dataframe(
                        hs[["upi_handle","SR_curr","SR_prev","SR_Delta","Vol_curr","Vol_prev","Vol_Delta"]]
                        .style.format({"SR_curr":"{:.2f}%","SR_prev":"{:.2f}%","SR_Delta":"{:.2f}%","Vol_curr":"{:.0f}","Vol_prev":"{:.0f}","Vol_Delta":"{:.0f}"})
                        .map(color_delta, subset=["SR_Delta","Vol_Delta"]),
                        use_container_width=True, hide_index=True)

                if mode_grp == "CARDS" and "cardtype" in mc.columns:
                    st.markdown("##### 🔍 Card Type Breakdown")
                    cs = compare_periods(mc, mp, ["paymentmode","cardtype"])
                    st.dataframe(
                        cs[["paymentmode","cardtype","SR_curr","SR_prev","SR_Delta","Vol_curr","Vol_prev","Vol_Delta"]]
                        .style.format({"SR_curr":"{:.2f}%","SR_prev":"{:.2f}%","SR_Delta":"{:.2f}%","Vol_curr":"{:.0f}","Vol_prev":"{:.0f}","Vol_Delta":"{:.0f}"})
                        .map(color_delta, subset=["SR_Delta","Vol_Delta"]),
                        use_container_width=True, hide_index=True)

            with col_b:
                trend = (mc.groupby("Day", observed=True).agg(SR=("is_success","mean"), Vol=("transactionid","count")).reset_index())
                trend["SR"] *= 100
                fig = go.Figure([
                    go.Bar(x=trend["Day"], y=trend["Vol"], name="Volume", marker_color="rgba(135,206,250,0.6)", hovertemplate="<b>Vol:</b> %{y:.0f}<extra></extra>"),
                    go.Scatter(x=trend["Day"], y=trend["SR"], name="SR %", yaxis="y2", line=dict(color="red", width=3), hovertemplate="<b>SR:</b> %{y:.2f}%<extra></extra>"),
                ])
                fig.update_layout(title=f"{mode_grp} Trend", yaxis=dict(title="Volume"), yaxis2=dict(title="SR %", overlaying="y", side="right", range=[0,100]), hovermode="x unified")
                st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})

            st.subheader("Why did it drop?")
            fc1, fc2 = st.columns(2)
            with fc1:
                st.markdown("**1. PG Performance**")
                if "pg" in mc.columns:
                    pg = compare_periods(mc, mp, "pg").sort_values("SR_Delta")
                    st.dataframe(
                        pg[["pg","SR_curr","SR_prev","SR_Delta","Vol_curr","Vol_prev","Vol_Delta"]]
                        .style.format({"SR_curr":"{:.2f}%","SR_prev":"{:.2f}%","SR_Delta":"{:.2f}%","Vol_curr":"{:.0f}","Vol_prev":"{:.0f}","Vol_Delta":"{:.0f}"})
                        .map(color_delta, subset=["SR_Delta","Vol_Delta"]),
                        use_container_width=True, hide_index=True)
            with fc2:
                st.markdown("**2. Error Analysis**")
                spikes = get_failure_spike(mc, mp, ["txmsg"], mode_grp)
                if not spikes.empty:
                    ds = spikes[["txmsg","curr_count","prev_count","spike","contribution","Context"]].copy()
                    ds.columns = ["Error Message","Curr Vol","Prev Vol","Vol Spike","Contrib %","Context"]
                    st.dataframe(
                        ds.style.format({"Curr Vol":"{:.0f}","Prev Vol":"{:.0f}","Vol Spike":"{:.0f}","Contrib %":"{:.2f}%"})
                        .background_gradient(subset=["Vol Spike"], cmap="Reds"),
                        use_container_width=True, hide_index=True)
                else:
                    st.info("No specific error spike detected.")

def render_summary_tab(df: pd.DataFrame):
    st.header("📝 Smart Day-over-Day Analysis")
    ss1, ss2 = st.columns(2)
    
    # Safely get min and max dates
    min_date = df["Day"].min()
    max_date = df["Day"].max()

    with ss1: s_start = st.date_input("Start Date", value=min_date)
    with ss2: s_end   = st.date_input("End Date",   value=max_date)

    # CRITICAL FIX: Convert Streamlit datetime.date outputs to pd.Timestamp to match df["Day"]
    s_start_ts = pd.to_datetime(s_start)
    s_end_ts   = pd.to_datetime(s_end)

    sum_merch = st.multiselect("Filter Merchant (Optional)", sorted(str(x) for x in df["merchantid"].unique() if pd.notna(x)), default=[])
    
    # Filter using correctly typed Timestamps
    sum_df = df[(df["Day"] >= s_start_ts) & (df["Day"] <= s_end_ts)]
    
    if sum_merch: sum_df = sum_df[sum_df["merchantid"].astype(str).isin(sum_merch)]

    if sum_df.empty:
        st.error("No data for selected range.")
        return
    dates = sorted(sum_df["Day"].unique())
    if len(dates) < 2:
        st.warning("Need at least 2 days of data.")
        return

    st.subheader(f"📊 Daily Deep Dives ({len(dates)-1} comparisons)")
    for i in range(1, len(dates)):
        cd = dates[i]; pd_ = dates[i-1]
        dc = sum_df[sum_df["Day"] == cd]
        dp = sum_df[sum_df["Day"] == pd_]

        cv = len(dc); pv = len(dp)
        csr = dc["is_success"].sum()/cv*100 if cv else 0
        psr = dp["is_success"].sum()/pv*100 if pv else 0
        dsr = csr - psr; dv = cv - pv
        icon = "📉" if dsr < -1 else "✅"

        # Safely convert to pd.Timestamp for string formatting
        cd_ts = pd.to_datetime(cd)
        pd_ts = pd.to_datetime(pd_)

        with st.expander(f"{icon} **{cd_ts.strftime('%d-%b')}** (vs {pd_ts.strftime('%d-%b')}) | SR: {csr:.1f}% ({dsr:+.1f}%) | Vol: {pv} → {cv} ({dv:+})"):
            st.info(generate_day_summary(dc, dp))
            t1, t2, t3, t4 = st.tabs(["📉 Success Rate","🚧 User Dropped","💥 Failed","⏳ Incomplete"])
            with t1:
                sm = compare_periods(dc, dp, "paymentmode").sort_values("SR_Delta")
                st.dataframe(
                    sm[["paymentmode","SR_curr","SR_prev","SR_Delta","Vol_curr"]]
                    .style.format({"SR_curr":"{:.1f}%","SR_prev":"{:.1f}%","SR_Delta":"{:+.1f}%","Vol_curr":"{:.0f}"})
                    .map(color_delta, subset=["SR_Delta"]),
                    use_container_width=True, hide_index=True)
            with t2: render_metric_tab(dc, dp, "is_userdrop",   "User Drops")
            with t3: render_metric_tab(dc, dp, "is_failed",     "Technical Failures")
            with t4: render_metric_tab(dc, dp, "is_incomplete", "Incomplete Txns")
