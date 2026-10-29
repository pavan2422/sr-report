"""Automatic root-cause drill-down for an SR change between two periods.

Algorithm (greedy, explainable):
  1. Score every candidate dimension by how much of the change its single worst segment
     explains (see compare.dimension_scores).
  2. Pick the best dimension; take its worst segment if that segment is significant,
     has enough volume and explains at least `min_share` of the change being explained.
  3. Filter both periods to that segment and repeat on the remaining dimensions, now
     explaining that segment's own SR change (its RATE effect). Each step's impact is
     re-expressed in pp of the OVERALL SR so the path reads consistently.
  4. Stop at `max_depth`, when nothing is significant, or when volume gets too small.

It also reports, at the top level, the split between mix and rate effects, the volume
drivers and the failure categories whose rates moved most.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import polars as pl

from ..constants import DRIVER_DIMENSIONS
from ..metrics import vol
from .compare import compare, dimension_scores, totals, two_prop_p


@dataclass
class Step:
    dimension: str
    segment: str
    sr_prev: float | None
    sr_curr: float | None
    vol_prev: int
    vol_curr: int
    impact_overall_pp: float     # contribution to the overall SR change
    rate_overall_pp: float
    mix_overall_pp: float
    share_of_change: float       # fraction of the overall change
    significant: bool
    p_value: float | None


@dataclass
class DriverReport:
    sr_prev: float | None
    sr_curr: float | None
    vol_prev: int
    vol_curr: int
    delta_pp: float
    path: list[Step] = field(default_factory=list)
    dimension_table: pl.DataFrame | None = None
    top_segments: dict[str, pl.DataFrame] = field(default_factory=dict)
    failure_shift: pl.DataFrame | None = None
    volume_drivers: pl.DataFrame | None = None
    hotspots: pl.DataFrame | None = None
    p_value: float | None = None
    notes: list[str] = field(default_factory=list)


def _seg_filter(col: str, value: str) -> pl.Expr:
    return pl.col(col).cast(pl.Utf8).fill_null("(blank)") == value


def failure_shift(cur: pl.DataFrame, prev: pl.DataFrame) -> pl.DataFrame:
    """Change in each non-success outcome category as % of all attempts (pp)."""
    if "failure_category" not in cur.columns:
        return pl.DataFrame()
    def rates(df, sfx):
        n = max(vol(df), 1)
        return (df.filter(pl.col("failure_category").is_not_null())
                .group_by(pl.col("failure_category").cast(pl.Utf8))
                .agg(pl.col("w").sum().alias(f"n_{sfx}"))
                .with_columns((pl.col(f"n_{sfx}") / n * 100).alias(f"rate_{sfx}")))
    m = rates(cur, "c").join(rates(prev, "p"), on="failure_category", how="full", coalesce=True).fill_null(0)
    return (m.with_columns((pl.col("rate_c") - pl.col("rate_p")).alias("Δ (pp of attempts)"))
            .select(pl.col("failure_category").alias("Outcome"), pl.col("n_p").alias("Count prev"),
                    pl.col("n_c").alias("Count curr"), pl.col("rate_p").round(2).alias("% of attempts prev"),
                    pl.col("rate_c").round(2).alias("% of attempts curr"), pl.col("Δ (pp of attempts)").round(2))
            .sort("Δ (pp of attempts)", descending=True))


def hotspots(cur: pl.DataFrame, prev: pl.DataFrame, dims: list[str], min_volume: int = 50,
             top_n: int = 15, fdr: float = 0.05,
             p_max: float = 0.01) -> pl.DataFrame:
    """Search single dimensions AND pairs of dimensions for the cells that hurt SR most.

    A localised incident (one PG, one flow, a few hours) is often invisible in any single
    dimension at day level but obvious in the right pair (e.g. pg x sub_category, or
    pg x hour_of_day). Cells are ranked by their impact on overall SR (pp), keeping only
    statistically significant cells with enough volume in both periods. Pairs whose impact
    is just their parent single segment repeated are removed.

    Confidence: "High" = survives Benjamini-Hochberg FDR control across every cell tested;
    "Medium" = p < 0.01 on its own (worth a look, could be noise given many cells tested).
    """
    from itertools import combinations
    dims = [d for d in dims if d in cur.columns]
    rows = []
    for combo in [[d] for d in dims] + [list(c) for c in combinations(dims, 2)]:
        t = compare(cur, prev, combo, min_volume=min_volume)
        t = t.filter((pl.col("Vol curr") >= min_volume) & (pl.col("Vol prev") >= min_volume)
                     & pl.col("p_value").is_not_null())
        for d in combo:
            t = t.filter(pl.col(d) != "(blank)")
        for r in t.iter_rows(named=True):
            rows.append({
                "Segment": " & ".join(f"{d}={r[d]}" for d in combo), "Dims": len(combo),
                "Vol prev": r["Vol prev"], "Vol curr": r["Vol curr"], "SR prev %": r["SR prev %"],
                "SR curr %": r["SR curr %"], "SR Δ (pp)": r["SR Δ (pp)"],
                "Impact on overall SR (pp)": r["Impact (pp)"], "Rate effect (pp)": r["Rate effect (pp)"],
                "Mix effect (pp)": r["Mix effect (pp)"], "p_value": r["p_value"],
            })
    if not rows:
        return pl.DataFrame()
    allc = pl.DataFrame(rows)
    # Benjamini-Hochberg false-discovery control across every cell tested
    m = allc.height
    allc = allc.sort("p_value").with_columns(pl.int_range(1, m + 1).alias("_rank"))
    allc = allc.with_columns((pl.col("p_value") * m / pl.col("_rank")).alias("_q"))
    allc = allc.with_columns(pl.col("_q").reverse().cum_min().reverse().clip(upper_bound=1.0).alias("q_value")).drop("_rank", "_q")
    out = (allc.filter((pl.col("p_value") < p_max) & (pl.col("Impact on overall SR (pp)") < 0))
           .with_columns(pl.when(pl.col("q_value") < fdr).then(pl.lit("High")).otherwise(pl.lit("Medium"))
                         .alias("Confidence"))
           .sort("Impact on overall SR (pp)"))
    # the same traffic described two ways (e.g. UPI_COLLECT == blank bank) -> keep the first
    out = out.unique(subset=["Vol prev", "Vol curr", "SR prev %", "SR curr %"], keep="first", maintain_order=True)
    singles = {r["Segment"]: r["Impact on overall SR (pp)"] for r in out.filter(pl.col("Dims") == 1).iter_rows(named=True)}
    keep = []
    for r in out.iter_rows(named=True):
        if r["Dims"] == 2:
            parents = r["Segment"].split(" & ")
            if any(p in singles and abs(singles[p] - r["Impact on overall SR (pp)"]) < 0.1 * abs(singles[p]) for p in parents):
                keep.append(False); continue
        keep.append(True)
    return out.filter(pl.Series(keep, dtype=pl.Boolean)).head(top_n)


def explain(cur: pl.DataFrame, prev: pl.DataFrame, dims: list[str] | None = None, max_depth: int = 4,
            min_volume: int = 50, min_share: float = 0.15, p_max: float = 0.01,
            overall_p_max: float = 0.05) -> DriverReport:
    dims = [d for d in (dims or DRIVER_DIMENSIONS) if d in cur.columns]
    tc, tp = totals(cur), totals(prev)
    rep = DriverReport(sr_prev=tp["SR"], sr_curr=tc["SR"], vol_prev=tp["Volume"], vol_curr=tc["Volume"],
                       delta_pp=(tc["SR"] - tp["SR"]) if tc["SR"] is not None and tp["SR"] is not None else 0.0)
    if not vol(cur) or not vol(prev):
        rep.notes.append("One of the periods has no data.")
        return rep

    rep.dimension_table = dimension_scores(cur, prev, dims, min_volume=min_volume)
    for d in dims:
        rep.top_segments[d] = compare(cur, prev, [d], min_volume=min_volume)
    rep.failure_shift = failure_shift(cur, prev)
    hs_dims = dims + (["hour_of_day"] if "hour_of_day" in cur.columns and "hour_of_day" not in dims else [])
    rep.hotspots = hotspots(cur, prev, hs_dims, min_volume=min_volume)
    if "merchantid" in cur.columns:
        vd = compare(cur, prev, ["merchantid"], min_volume=min_volume)
        tot = vd.get_column("Vol Δ").sum()
        rep.volume_drivers = (vd.with_columns((pl.col("Vol Δ") / (tot if tot else 1) * 100).round(1)
                                              .alias("% of volume change"))
                              .sort("Vol Δ").select("merchantid", "Vol prev", "Vol curr", "Vol Δ", "Vol Δ %",
                                                    "% of volume change", "SR prev %", "SR curr %"))

    direction = -1 if rep.delta_pp < 0 else 1
    rep.p_value = two_prop_p(tc["Success"], tc["Volume"], tp["Success"], tp["Volume"])
    if abs(rep.delta_pp) < 0.05 or (rep.p_value is not None and rep.p_value >= overall_p_max):
        rep.notes.append(f"The overall SR change ({rep.delta_pp:+.2f} pp) is within normal day-to-day noise "
                         f"(p = {rep.p_value:.2f}), so no drill-down was attempted. Hotspots below may still "
                         f"show localised problems that cancelled out elsewhere.")
        return rep

    c_sub, p_sub = cur, prev
    remaining = list(dims)
    scale = 1.0                 # share of overall current volume represented by the subset
    target = rep.delta_pp        # pp of overall SR still being explained
    for _ in range(max_depth):
        scores = dimension_scores(c_sub, p_sub, remaining, min_volume=min_volume)
        if scores.is_empty():
            break
        picked = None
        for row in scores.iter_rows(named=True):
            imp = row["top_impact_pp"] * scale
            if row["top_segment"] == "(blank)" or imp * direction <= 0 or abs(imp) < min_share * abs(target):
                continue
            tab = compare(c_sub, p_sub, [row["dimension"]], min_volume=min_volume)
            r = tab.filter(pl.col(row["dimension"]) == row["top_segment"]).row(0, named=True)
            if r["p_value"] is None or r["p_value"] >= p_max:
                continue
            if r["Vol curr"] >= 0.99 * vol(c_sub) and r["Vol prev"] >= 0.99 * vol(p_sub):
                continue  # alias of the current subset (e.g. IPG -> CARDS), adds nothing
            picked = row
            break
        if picked is None:
            break
        d, seg = picked["dimension"], picked["top_segment"]
        step = Step(dimension=d, segment=seg, sr_prev=r["SR prev %"], sr_curr=r["SR curr %"],
                    vol_prev=r["Vol prev"], vol_curr=r["Vol curr"],
                    impact_overall_pp=r["Impact (pp)"] * scale, rate_overall_pp=r["Rate effect (pp)"] * scale,
                    mix_overall_pp=r["Mix effect (pp)"] * scale,
                    share_of_change=(r["Impact (pp)"] * scale) / rep.delta_pp if rep.delta_pp else 0.0,
                    significant=r["Significant"], p_value=r["p_value"])
        rep.path.append(step)

        c_next = c_sub.filter(_seg_filter(d, seg))
        p_next = p_sub.filter(_seg_filter(d, seg))
        if vol(c_next) < min_volume or vol(p_next) < min_volume:
            break
        # inside the segment we explain its RATE effect (mix was attributed at this level)
        scale = scale * (vol(c_next) / max(vol(c_sub), 1))
        target = step.rate_overall_pp
        c_sub, p_sub = c_next, p_next
        remaining = [x for x in remaining if x != d]
        if abs(target) < 0.02:
            break
    if not rep.path:
        rep.notes.append("No single segment explains a meaningful share of the change; the move is "
                         "broad-based or driven by traffic mix. See hotspots and the dimension table.")
    return rep
