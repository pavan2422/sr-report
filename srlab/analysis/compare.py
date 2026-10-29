"""Period-vs-period comparison with an exact SR change decomposition.

For overall SR  S = sum_i w_i * s_i   (w_i = volume share of segment i, s_i = its SR)

    dS = sum_i (w_c,i - w_p,i) * (s_p,i - S_p)     <- MIX effect   (traffic moved toward
                                                       segments that were already worse/better)
       + sum_i  w_c,i * (s_c,i - s_p,i)           <- RATE effect  (the segment itself got
                                                       worse/better)

This identity is exact (the mix terms sum to the same total whether or not they are
centred on S_p; centring makes each segment's mix term interpretable). New segments use
s_p = S_p (no mix term, rate measured against the old average); vanished segments only
have a mix term. Each segment's Impact (pp) = mix + rate, and the Impacts add up to the
overall SR change exactly.
"""
from __future__ import annotations

import math

import polars as pl

from ..metrics import agg_exprs, vol


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def two_prop_p(s1: int, n1: int, s2: int, n2: int) -> float | None:
    """Two-sided p-value for a difference in proportions (pooled z-test)."""
    if n1 <= 0 or n2 <= 0:
        return None
    p = (s1 + s2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    if se == 0:
        return 1.0 if s1 / n1 == s2 / n2 else 0.0
    z = (s1 / n1 - s2 / n2) / se
    return 2 * (1 - _norm_cdf(abs(z)))


def totals(df: pl.DataFrame) -> dict:
    r = df.select(agg_exprs()).row(0, named=True)
    v = r["Volume"] or 0
    r["SR"] = (r["Success"] / v * 100) if v else None
    return r


def compare(cur: pl.DataFrame, prev: pl.DataFrame, dims: list[str], min_volume: int = 30,
            alpha: float = 0.05) -> pl.DataFrame:
    """Segment table for cur vs prev with mix/rate decomposition, volume change and significance.

    Columns are in percentage points (pp) where relevant. Rows are sorted by Impact (pp),
    most negative first.
    """
    dims = [d for d in dims if d in cur.columns and d in prev.columns]
    keys = dims if dims else None
    def g(df, sfx):
        a = [pl.col("w").sum().alias(f"vol_{sfx}"), pl.col("is_success").cast(pl.Int64).sum().alias(f"succ_{sfx}"),
             pl.col("is_failed").cast(pl.Int64).sum().alias(f"fail_{sfx}"),
             pl.col("is_userdrop").cast(pl.Int64).sum().alias(f"ud_{sfx}"),
             pl.col("success_amount").sum().alias(f"gmv_{sfx}")]
        out = df.group_by(keys).agg(a) if keys else df.select(a)
        return out.with_columns([pl.col(c).cast(pl.Utf8).fill_null("(blank)") for c in dims])

    c, p = g(cur, "c"), g(prev, "p")
    m = c.join(p, on=dims, how="full", coalesce=True) if dims else pl.concat([c, p], how="horizontal")
    m = m.with_columns([pl.col(x).fill_null(0) for x in m.columns if x not in dims])

    Vc, Vp = vol(cur), vol(prev)
    Sp = (prev.get_column("is_success").sum() / Vp) if Vp else 0.0
    m = m.with_columns([
        (pl.col("vol_c") / max(Vc, 1)).alias("w_c"),
        (pl.col("vol_p") / max(Vp, 1)).alias("w_p"),
        pl.when(pl.col("vol_c") > 0).then(pl.col("succ_c") / pl.col("vol_c")).otherwise(None).alias("s_c"),
        pl.when(pl.col("vol_p") > 0).then(pl.col("succ_p") / pl.col("vol_p")).otherwise(None).alias("s_p"),
    ])
    sp_eff = pl.col("s_p").fill_null(Sp)
    m = m.with_columns([
        ((pl.col("w_c") - pl.col("w_p")) * (sp_eff - Sp) * 100).alias("Mix effect (pp)"),
        pl.when(pl.col("vol_c") > 0).then(pl.col("w_c") * (pl.col("s_c") - sp_eff) * 100).otherwise(0.0)
          .alias("Rate effect (pp)"),
    ]).with_columns((pl.col("Mix effect (pp)") + pl.col("Rate effect (pp)")).alias("Impact (pp)"))

    pvals = [two_prop_p(int(r[0]), int(r[1]), int(r[2]), int(r[3]))
             for r in m.select("succ_c", "vol_c", "succ_p", "vol_p").iter_rows()]
    m = m.with_columns(pl.Series("p_value", pvals, dtype=pl.Float64))
    enough = (pl.col("vol_c") >= min_volume) & (pl.col("vol_p") >= min_volume)
    m = m.with_columns((enough & (pl.col("p_value") < alpha)).fill_null(False).alias("Significant"))

    out = m.select(dims + [
        pl.col("vol_p").alias("Vol prev"), pl.col("vol_c").alias("Vol curr"),
        (pl.col("vol_c") - pl.col("vol_p")).alias("Vol Δ"),
        pl.when(pl.col("vol_p") > 0).then((pl.col("vol_c") / pl.col("vol_p") - 1) * 100).otherwise(None).round(1).alias("Vol Δ %"),
        (pl.col("w_p") * 100).round(2).alias("Share prev %"), (pl.col("w_c") * 100).round(2).alias("Share curr %"),
        (pl.col("s_p") * 100).round(2).alias("SR prev %"), (pl.col("s_c") * 100).round(2).alias("SR curr %"),
        ((pl.col("s_c") - pl.col("s_p")) * 100).round(2).alias("SR Δ (pp)"),
        pl.when(pl.col("vol_p") > 0).then(pl.col("fail_p") / pl.col("vol_p") * 100).round(2).alias("Fail prev %"),
        pl.when(pl.col("vol_c") > 0).then(pl.col("fail_c") / pl.col("vol_c") * 100).round(2).alias("Fail curr %"),
        pl.col("Mix effect (pp)").round(3), pl.col("Rate effect (pp)").round(3), pl.col("Impact (pp)").round(3),
        (pl.col("gmv_c") - pl.col("gmv_p")).alias("GMV Δ"),
        pl.col("p_value").round(4), "Significant",
        pl.col("Impact (pp)").alias("_impact_raw"),
    ])
    return out.sort("_impact_raw").drop("_impact_raw")


def dimension_scores(cur: pl.DataFrame, prev: pl.DataFrame, dims: list[str], min_volume: int = 30) -> pl.DataFrame:
    """How well each dimension localises the SR change.

    concentration = |impact of the single biggest segment in the direction of the change|
                    / |total change|. A dimension where one segment explains most of the
                    move is the best place to look next.
    """
    t_c, t_p = totals(cur), totals(prev)
    if t_c["SR"] is None or t_p["SR"] is None:
        return pl.DataFrame()
    delta = t_c["SR"] - t_p["SR"]
    rows = []
    for d in dims:
        if d not in cur.columns:
            continue
        tab = compare(cur, prev, [d], min_volume=min_volume)
        if tab.is_empty():
            continue
        top = tab.row(0, named=True) if delta <= 0 else tab.sort("Impact (pp)", descending=True).row(0, named=True)
        rows.append({
            "dimension": d, "top_segment": top[d], "top_impact_pp": top["Impact (pp)"],
            "top_rate_pp": top["Rate effect (pp)"], "top_mix_pp": top["Mix effect (pp)"],
            "top_significant": top["Significant"], "segments": tab.height,
            "concentration": abs(top["Impact (pp)"]) / abs(delta) if delta else 0.0,
            "mix_total_pp": tab.get_column("Mix effect (pp)").sum(),
            "rate_total_pp": tab.get_column("Rate effect (pp)").sum(),
        })
    if not rows:
        return pl.DataFrame()
    return pl.DataFrame(rows).sort("concentration", descending=True)
