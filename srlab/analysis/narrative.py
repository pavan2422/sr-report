"""Deterministic plain-English summary of an SR change (no LLM, every number traceable)."""
from __future__ import annotations

import polars as pl

from ..constants import DIMENSIONS
from ..metrics import vol
from .drivers import DriverReport, _seg_filter


def _label(dim: str) -> str:
    return DIMENSIONS.get(dim, dim)


def _pp(x: float) -> str:
    return f"{x:+.2f} pp"


def _pct(x) -> str:
    return "n/a" if x is None else f"{x:.2f}%"


def error_shift(cur: pl.DataFrame, prev: pl.DataFrame, col: str, top: int = 5) -> pl.DataFrame:
    """Errors whose share of attempts increased most (non-success rows only)."""
    if col not in cur.columns:
        return pl.DataFrame()
    def cnt(df, sfx):
        n = max(vol(df), 1)
        return (df.filter(pl.col("txstatus") != "SUCCESS").group_by(pl.col(col).cast(pl.Utf8).fill_null("(blank)"))
                .agg(pl.col("w").sum().alias(f"n_{sfx}")).with_columns((pl.col(f"n_{sfx}") / n * 100).alias(f"r_{sfx}")))
    m = cnt(cur, "c").join(cnt(prev, "p"), on=col, how="full", coalesce=True).fill_null(0)
    return (m.with_columns((pl.col("r_c") - pl.col("r_p")).round(2).alias("Δ (pp of attempts)"))
            .sort("Δ (pp of attempts)", descending=True).head(top)
            .select(col, pl.col("n_p").alias("Prev"), pl.col("n_c").alias("Curr"),
                    pl.col("r_p").round(2).alias("Prev %"), pl.col("r_c").round(2).alias("Curr %"),
                    "Δ (pp of attempts)"))


def summarize_change(rep: DriverReport, cur: pl.DataFrame, prev: pl.DataFrame, cur_label: str, prev_label: str,
                     incidents: pl.DataFrame | None = None) -> str:
    lines: list[str] = []
    if rep.sr_curr is None or rep.sr_prev is None:
        return "Not enough data in one of the periods to compare."
    vol_chg = (rep.vol_curr / rep.vol_prev - 1) * 100 if rep.vol_prev else 0.0
    verb = "fell" if rep.delta_pp < 0 else "rose"
    lines.append(f"### SR {verb} {abs(rep.delta_pp):.2f} pp: {_pct(rep.sr_prev)} → {_pct(rep.sr_curr)}")
    lines.append(f"{cur_label} vs {prev_label}. Volume {rep.vol_prev:,} → {rep.vol_curr:,} ({vol_chg:+.1f}%).")

    # mix vs rate using the most "structural" dimension available
    if rep.dimension_table is not None and not rep.dimension_table.is_empty():
        dt = rep.dimension_table
        for d in ["sub_category", "mode_family", "paymentmode"]:
            row = dt.filter(pl.col("dimension") == d)
            if not row.is_empty():
                r = row.row(0, named=True)
                lines.append("")
                lines.append(f"**Mix vs performance** (by {_label(d).lower()}): traffic-mix shift {_pp(r['mix_total_pp'])}, "
                             f"segment performance {_pp(r['rate_total_pp'])}.")
                if abs(r["mix_total_pp"]) >= 0.25 * abs(rep.delta_pp) and abs(r["mix_total_pp"]) > 0.1:
                    tab = rep.top_segments.get(d)
                    if tab is not None and not tab.is_empty():
                        shifted = tab.sort("Mix effect (pp)").row(0, named=True)
                        lines.append(f"Part of the move is **mix**, not breakage: {_label(d).lower()} "
                                     f"'{shifted[d]}' went from {shifted['Share prev %']}% to {shifted['Share curr %']}% "
                                     f"of traffic (its SR is {shifted['SR curr %']}%).")
                break

    if rep.path:
        lines.append("")
        lines.append("**Where it happened** (automatic drill-down):")
        for i, s in enumerate(rep.path, 1):
            lines.append(f"{i}. {_label(s.dimension)} = **{s.segment}**: SR {_pct(s.sr_prev)} → {_pct(s.sr_curr)} "
                         f"on {s.vol_curr:,} txns; impact on overall SR {_pp(s.impact_overall_pp)} "
                         f"({abs(s.share_of_change) * 100:.0f}% of the change).")
        sub_c, sub_p = cur, prev
        for s in rep.path:
            sub_c, sub_p = sub_c.filter(_seg_filter(s.dimension, s.segment)), sub_p.filter(_seg_filter(s.dimension, s.segment))
        for col in ["pgerrorcode", "cferrordescription", "txmsg"]:
            es = error_shift(sub_c, sub_p, col, top=3)
            if not es.is_empty() and es.row(0, named=True)["Δ (pp of attempts)"] > 0.5:
                top = es.row(0, named=True)
                lines.append(f"   - Inside this slice the error that grew most is **{top[col]}**: "
                             f"{top['Prev %']}% → {top['Curr %']}% of attempts ({top['Prev']:,} → {top['Curr']:,}).")
                break
    elif rep.notes:
        lines.append("")
        lines.extend(f"_{n}_" for n in rep.notes)

    if rep.hotspots is not None and not rep.hotspots.is_empty():
        lines.append("")
        lines.append("**Top hotspots** (segments and segment pairs hurting SR most):")
        for r in rep.hotspots.head(5).iter_rows(named=True):
            lines.append(f"- {r['Segment'].replace('&', '×')}: {r['SR prev %']}% → {r['SR curr %']}% "
                         f"on {r['Vol curr']:,} txns, {_pp(r['Impact on overall SR (pp)'])} ({r['Confidence']} confidence)")

    if rep.failure_shift is not None and not rep.failure_shift.is_empty():
        up = rep.failure_shift.filter(pl.col("Δ (pp of attempts)") >= 0.2)
        if not up.is_empty():
            lines.append("")
            lines.append("**Outcomes that increased:** " + "; ".join(
                f"{r['Outcome']} {r['% of attempts prev']}% → {r['% of attempts curr']}% of attempts"
                for r in up.head(3).iter_rows(named=True)) + ".")

    if incidents is not None and not incidents.is_empty():
        lines.append("")
        lines.append("**Time-boxed incidents** (hourly SR far below the same hours on previous days):")
        dims = [c for c in incidents.columns if c not in ("Start", "End", "Buckets", "Volume", "Worst z", "SR %",
                                                          "Baseline SR %", "Missed successes (est.)")]
        for r in incidents.head(5).iter_rows(named=True):
            seg = " × ".join(str(r[d]) for d in dims) or "All traffic"
            lines.append(f"- {seg}: {r['Start']:%d %b %H:%M}–{r['End']:%H:%M}, SR {r['SR %']}% vs baseline "
                         f"{r['Baseline SR %']}%, ~{r['Missed successes (est.)']:,} missed successes")

    if rep.volume_drivers is not None and abs(vol_chg) >= 5 and not rep.volume_drivers.is_empty():
        vd = rep.volume_drivers.sort("Vol Δ", descending=vol_chg > 0).head(3)
        lines.append("")
        lines.append("**Volume change driven by:** " + "; ".join(
            f"MID {r['merchantid']} {r['Vol Δ']:+,} ({r['Vol Δ %']}%)" for r in vd.iter_rows(named=True)) + ".")

    lines.append("")
    lines.append("**Suggested next checks**")
    lines.extend(_next_checks(rep, incidents))
    return "\n".join(lines)


def _next_checks(rep: DriverReport, incidents: pl.DataFrame | None) -> list[str]:
    out = []
    dims = {s.dimension: s.segment for s in rep.path}
    fs = rep.failure_shift
    top_outcome = None
    if fs is not None and not fs.is_empty() and fs.row(0, named=True)["Δ (pp of attempts)"] > 0.2:
        top_outcome = fs.row(0, named=True)["Outcome"]
    if "pg" in dims:
        out.append(f"- Check PG **{dims['pg']}** health/status for the period; compare against the same flow on "
                   f"other PGs to confirm it is PG-specific, and review routing/fallback for it.")
    if top_outcome == "ISSUER / BANK":
        out.append("- Issuer/bank-side declines rose: check bank downtime notices and whether the drop is "
                   "concentrated on specific banks or UPI handles.")
    if top_outcome == "USER DROPPED":
        out.append("- User drops rose: look for checkout/app-side changes, OTP/redirect latency, or a shift to "
                   "collect flows.")
    if top_outcome == "CUSTOMER":
        out.append("- Customer-side failures rose (PIN/OTP/funds): often mix-driven; check if a new merchant or "
                   "audience segment is responsible.")
    if top_outcome == "PG / TECHNICAL":
        out.append("- Technical/time-out failures rose: check PG latency and error logs for the incident window.")
    if incidents is not None and not incidents.is_empty():
        out.append("- Pull raw transactions for the incident window(s) above for the PG/bank escalation.")
    if not out:
        out.append("- No single cause dominates. Review the dimension table and per-merchant breakdown; "
                   "consider comparing a longer window.")
    return out
