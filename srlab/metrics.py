"""Single source of truth for SR metric definitions.

Definitions (all on attempt level, i.e. one row = one transaction attempt):
  Volume            rows (attempts)
  SR (%)            SUCCESS / Volume
  SR excl. UD (%)   SUCCESS / (Volume - USER_DROPPED)      ("SR without User Drops")
  Failure rate (%)  FAILED / Volume
  User drop (%)     USER_DROPPED / Volume
  GMV               sum(amount) of SUCCESS rows

Every row carries a weight `w` (1 for transaction-level data, `cnt` for pre-aggregated
pulls) and the status flags are already multiplied by it, so all metrics are plain sums.
"""
from __future__ import annotations

import polars as pl

def vol(df: pl.DataFrame) -> int:
    """Number of transactions represented by df (sum of weights)."""
    return int(df.get_column("w").sum()) if "w" in df.columns else df.height


AGG_COLS = ["Volume", "Success", "Failed", "UserDrops", "Incomplete", "Total_Value", "GMV", "nd_succ", "nd_vol"]


def agg_exprs() -> list[pl.Expr]:
    return [
        pl.col("w").sum().alias("Volume"),
        pl.col("is_success").cast(pl.Int64).sum().alias("Success"),
        pl.col("is_failed").cast(pl.Int64).sum().alias("Failed"),
        pl.col("is_userdrop").cast(pl.Int64).sum().alias("UserDrops"),
        pl.col("is_incomplete").cast(pl.Int64).sum().alias("Incomplete"),
        pl.col("amount").sum().alias("Total_Value"),
        pl.col("success_amount").sum().alias("GMV"),
        pl.col("nodrop_success").cast(pl.Int64).sum().alias("nd_succ"),
        pl.col("nodrop_flag").cast(pl.Int64).sum().alias("nd_vol"),
    ]


def base(df: pl.DataFrame, keys: list[str]) -> pl.DataFrame:
    """Additive aggregate at `keys` grain. Roll up further with rollup()."""
    if not keys:
        return df.select(agg_exprs())
    return df.group_by(keys).agg(agg_exprs())


def rollup(b: pl.DataFrame, keys: list[str]) -> pl.DataFrame:
    sums = [pl.col(c).sum() for c in AGG_COLS if c in b.columns]
    return b.select(sums) if not keys else b.group_by(keys).agg(sums)


def _safe_div(n: pl.Expr, d: pl.Expr) -> pl.Expr:
    return pl.when(d == 0).then(None).otherwise(n / d)


def with_rates(b: pl.DataFrame) -> pl.DataFrame:
    return b.with_columns([
        (pl.col("Volume") - pl.col("Success")).alias("Unsuccessful Count"),
        (_safe_div(pl.col("Success"), pl.col("Volume")) * 100).round(2).alias("SR (%)"),
        (_safe_div(pl.col("nd_succ"), pl.col("nd_vol")) * 100).round(2).alias("SR without User Drops (%)"),
        (_safe_div(pl.col("Failed"), pl.col("Volume")) * 100).round(2).alias("Failure Rate (%)"),
        (_safe_div(pl.col("UserDrops"), pl.col("Volume")) * 100).round(2).alias("User Drop Rate (%)"),
    ])


def summarize(df: pl.DataFrame, dims: list[str] | None = None, min_volume: int = 0) -> pl.DataFrame:
    """Readable SR table by `dims` (any columns), sorted by volume."""
    dims = [d for d in (dims or []) if d in df.columns]
    out = with_rates(base(df, dims))
    total = vol(df) or 1
    out = out.with_columns((pl.col("Volume") / total * 100).round(2).alias("% of Volume"))
    if min_volume:
        out = out.filter(pl.col("Volume") >= min_volume)
    keep = dims + ["Volume", "% of Volume", "SR (%)", "SR without User Drops (%)", "Failure Rate (%)",
                   "User Drop Rate (%)", "Success", "Failed", "UserDrops", "Incomplete", "GMV"]
    return out.select(keep).sort("Volume", descending=True)
