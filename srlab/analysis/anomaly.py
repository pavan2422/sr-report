"""Time-series anomaly detection on SR and volume.

For every (segment, time bucket) we build a baseline from comparable buckets in the
lookback window -- the same hour of day on previous days for hourly grain, or the
previous N days for daily grain -- pooled (sum of successes / sum of volume) so that
low-volume buckets don't make the baseline noisy.

SR anomaly:     z = (sr - base_sr) / sqrt(base_sr * (1 - base_sr) / volume)  <= -z_min
                AND drop >= min_drop_pp AND volume >= min_volume
Volume anomaly: volume < vol_low * baseline median volume (or > vol_high * median)

Consecutive anomalous buckets of the same segment are merged into incidents, with an
estimate of "missed successes" = sum(volume * (base_sr - sr)).
"""
from __future__ import annotations

import polars as pl


def _bucket(df: pl.DataFrame, grain: str) -> pl.DataFrame:
    if grain == "hour":
        return df.with_columns(pl.col("txtime").dt.truncate("1h").alias("bucket"))
    return df.with_columns(pl.col("txtime").dt.truncate("1d").alias("bucket"))


def series(df: pl.DataFrame, dims: list[str], grain: str = "hour") -> pl.DataFrame:
    dims = [d for d in dims if d in df.columns]
    b = _bucket(df, grain)
    keys = dims + ["bucket"]
    out = (b.group_by(keys).agg(pl.col("w").sum().alias("vol"), pl.col("is_success").cast(pl.Int64).sum().alias("succ"))
           .with_columns([pl.col(d).cast(pl.Utf8).fill_null("(blank)") for d in dims]))
    return out.sort(keys)


def detect(df: pl.DataFrame, dims: list[str], grain: str = "hour", lookback: int = 7, z_min: float = 4.0,
           min_volume: int = 30, min_drop_pp: float = 5.0, vol_low: float = 0.5, vol_high: float = 2.0,
           since=None) -> pl.DataFrame:
    """Return anomalous buckets. `since` (datetime) limits which buckets are reported."""
    dims = [d for d in dims if d in df.columns]
    s = series(df, dims, grain)
    if s.is_empty():
        return s
    s = s.with_columns(pl.col("bucket").dt.hour().alias("_hod"), pl.col("bucket").dt.date().alias("_day"))
    seg_key = dims + (["_hod"] if grain == "hour" else [])
    # baseline: comparable buckets from the previous `lookback` days (strictly earlier days)
    left = s.select(seg_key + ["bucket", "_day"])
    right = s.select(seg_key + [pl.col("_day").alias("_bday"), pl.col("vol").alias("_bvol"), pl.col("succ").alias("_bsucc")])
    j = left.join(right, on=seg_key, how="inner") if seg_key else left.join(right, how="cross")
    j = j.filter((pl.col("_bday") < pl.col("_day")) & (pl.col("_bday") >= pl.col("_day") - pl.duration(days=lookback)))
    base = j.group_by(seg_key + ["bucket"]).agg(
        pl.col("_bsucc").sum().alias("base_succ"), pl.col("_bvol").sum().alias("base_vol"),
        pl.col("_bvol").median().alias("base_vol_median"), pl.len().alias("base_n"))
    s = s.join(base, on=seg_key + ["bucket"], how="left")
    s = s.with_columns([
        (pl.col("succ") / pl.col("vol")).alias("sr"),
        (pl.col("base_succ") / pl.col("base_vol")).alias("base_sr"),
    ]).with_columns([
        ((pl.col("sr") - pl.col("base_sr")) / (pl.col("base_sr") * (1 - pl.col("base_sr")) / pl.col("vol")).sqrt()).alias("z"),
        ((pl.col("sr") - pl.col("base_sr")) * 100).alias("drop_pp"),
        (pl.col("vol") / pl.col("base_vol_median")).alias("vol_ratio"),
    ])
    sr_anom = ((pl.col("z") <= -z_min) & (pl.col("drop_pp") <= -min_drop_pp) & (pl.col("vol") >= min_volume))
    vol_anom = ((pl.col("base_vol_median") >= min_volume) & (pl.col("base_n") >= 3)
                & ((pl.col("vol_ratio") < vol_low) | (pl.col("vol_ratio") > vol_high)))
    s = s.with_columns([sr_anom.fill_null(False).alias("sr_anomaly"), vol_anom.fill_null(False).alias("vol_anomaly")])
    if since is not None:
        s = s.filter(pl.col("bucket") >= since)
    out = s.filter(pl.col("sr_anomaly") | pl.col("vol_anomaly"))
    return out.select(dims + ["bucket", "vol", "base_vol_median", "vol_ratio", "sr", "base_sr", "drop_pp", "z",
                              "sr_anomaly", "vol_anomaly"]).sort("bucket")


def incidents(anoms: pl.DataFrame, dims: list[str], grain: str = "hour") -> pl.DataFrame:
    """Merge consecutive SR-anomalous buckets per segment into incidents."""
    dims = [d for d in dims if d in anoms.columns]
    a = anoms.filter(pl.col("sr_anomaly"))
    if a.is_empty():
        return pl.DataFrame()
    step = pl.duration(hours=1) if grain == "hour" else pl.duration(days=1)
    a = a.sort(dims + ["bucket"]) if dims else a.sort("bucket")
    prev_bucket = pl.col("bucket").shift(1).over(dims) if dims else pl.col("bucket").shift(1)
    a = a.with_columns(((pl.col("bucket") - prev_bucket) != step).fill_null(True).alias("_new"))
    a = a.with_columns((pl.col("_new").cum_sum().over(dims) if dims else pl.col("_new").cum_sum()).alias("_grp"))
    agg = [pl.col("bucket").min().alias("Start"), pl.col("bucket").max().alias("End"),
           pl.len().alias("Buckets"), pl.col("vol").sum().alias("Volume"),
           (pl.col("sr") * pl.col("vol")).sum().alias("_s"), (pl.col("base_sr") * pl.col("vol")).sum().alias("_b"),
           pl.col("z").min().round(1).alias("Worst z")]
    g = a.group_by(dims + ["_grp"]).agg(agg) if dims else a.group_by("_grp").agg(agg)
    g = g.with_columns([
        (pl.col("_s") / pl.col("Volume") * 100).round(2).alias("SR %"),
        (pl.col("_b") / pl.col("Volume") * 100).round(2).alias("Baseline SR %"),
        (pl.col("_b") - pl.col("_s")).round(0).cast(pl.Int64).alias("Missed successes (est.)"),
    ])
    if grain == "hour":
        g = g.with_columns((pl.col("End") + pl.duration(hours=1)).alias("End"))
    return g.drop(["_grp", "_s", "_b"]).sort("Missed successes (est.)", descending=True)
