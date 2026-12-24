"""Loading, cleaning and enrichment of transaction-level data.

Ported from the original load_and_preprocess() with these fixes:
  * rows whose txtime cannot be parsed are COUNTED and reported (previously dropped silently)
  * duplicate transaction IDs are removed and reported
  * amount is Float64 (Float32 lost precision on crore-scale GMV sums)
  * Week is a true Monday-Sunday week whose label matches its contents
    (previously Sunday rows sat in a week labelled as ending the day before)
  * cards with no country are "UNKNOWN" consistently (previously IPG in card_category
    but OTHER in sub_category)
  * UPI variants such as SBC_UPI are treated as UPI for intent/collect classification
  * new derived columns: mode_family, failure_category, hour_of_day, week_start, is_failed...
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

import polars as pl

from .constants import (CARD_MODES, INCOMPLETE_STATUSES, KNOWN_STATUSES, PSP_MAP, REQUIRED_COLUMNS,
                        TIER_1_BANKS)
from .taxonomy import failure_category_expr

NULLS = ["NAN", "NONE", "nan", "None", "", "NaN", "null", "NULL"]

TIME_FORMATS = [
    # Metabase formatted exports, e.g. "January 1 2026 12:41 PM" (commas stripped first)
    "%B %-d %Y %-I:%M %p", "%B %d %Y %I:%M %p", "%B %-d %Y %I:%M %p", "%B %d %Y %-I:%M %p",
    "%B %-d %Y %-I:%M:%S %p",
    # ISO / common formats (Metabase unformatted export, DB extracts)
    "%Y-%m-%d %H:%M:%S%.f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
    "%d-%m-%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%d-%m-%Y %H:%M",
    "%Y-%m-%d",
]


@dataclass
class DataQuality:
    rows_read: int = 0
    rows_kept: int = 0
    transactions: int = 0
    aggregated: bool = False
    unparsed_time_rows: int = 0
    unparsed_time_samples: list[str] = field(default_factory=list)
    duplicate_txn_rows: int = 0
    missing_required: list[str] = field(default_factory=list)
    unknown_statuses: dict[str, int] = field(default_factory=dict)
    null_share: dict[str, float] = field(default_factory=dict)
    min_time: datetime | None = None
    max_time: datetime | None = None
    partial_last_day: date | None = None
    partial_last_day_note: str = ""
    # peer summaries without a day: "fail" (messages by PG / flow), "bank" (issuer), "amt" (amount band)
    peer_extra: dict = field(default_factory=dict)
    mcc_peers: pl.DataFrame | None = None   # MCC peer benchmark rows (row_type = MCC_PEERS), enriched
    mcc: str = ""

    @property
    def warnings(self) -> list[str]:
        w = []
        if self.missing_required:
            w.append(f"Missing required columns: {', '.join(self.missing_required)}")
        if self.unparsed_time_rows:
            w.append(f"{self.unparsed_time_rows:,} rows had an unreadable txtime and were excluded "
                     f"(e.g. {', '.join(repr(s) for s in self.unparsed_time_samples[:3])}).")
        if self.duplicate_txn_rows:
            w.append(f"{self.duplicate_txn_rows:,} duplicate transaction IDs were removed.")
        if self.unknown_statuses:
            w.append("Unrecognised txstatus values (counted as non-success): "
                     + ", ".join(f"{k} ({v:,})" for k, v in self.unknown_statuses.items()))
        if self.partial_last_day:
            w.append(self.partial_last_day_note)
        return w


def _clean_names(df: pl.DataFrame) -> pl.DataFrame:
    return df.rename({c: c.strip().lower().replace(" ", "_") for c in df.columns})


def read_csv(data: bytes | str) -> pl.DataFrame:
    """Read a CSV (bytes or path) with every column as text, like the original app."""
    return pl.read_csv(data, infer_schema_length=0, null_values=NULLS, ignore_errors=True,
                       truncate_ragged_lines=True)


def parse_txtime(col: pl.Expr) -> pl.Expr:
    norm = (col.cast(pl.Utf8).str.replace_all("T", " ").str.replace_all(",", "")
            .str.replace_all(r"\s+", " ").str.strip_chars().str.replace(r"Z$", ""))
    return pl.coalesce([norm.str.to_datetime(f, strict=False) for f in TIME_FORMATS])


def prepare(raw: pl.DataFrame) -> tuple[pl.DataFrame, DataQuality]:
    """Clean + enrich a raw text dataframe. Returns (df, data-quality report)."""
    dq = DataQuality(rows_read=raw.height)
    df = _clean_names(raw)
    peers = None
    if "row_type" in df.columns:  # question 23625 v3: merchant rows + MCC peer benchmark rows
        rt = pl.col("row_type").cast(pl.Utf8).str.strip_chars().str.to_uppercase()
        peers = df.filter(rt == "MCC_PEERS").drop("row_type")
        extra = {k: df.filter(rt == f"MCC_PEERS_{k.upper()}").drop("row_type") for k in ("fail", "bank", "amt")}
        mid = df.filter(rt == "MCC_PEERS_MID")      # one anonymous row per peer merchant: cnt = attempts, amount = successes
        if mid.height:
            dq.peer_extra["mid"] = [(r[0].strip().upper(), int(float(r[1])), int(float(r[2]))) for r in mid.select(
                pl.col("paymentmode", "cnt", "amount").cast(pl.Utf8)).iter_rows()]
        df = df.filter(~rt.str.starts_with("MCC_PEERS").fill_null(False)).drop("row_type")
        for k, x in extra.items():
            if x.height:   # only the failure rows carry a day (first day covered); an old date lets the rest pass the same cleaning
                day = pl.col("txtime").cast(pl.Utf8).str.strip_chars().replace("", None).fill_null("2020-01-01T00:00:00")
                dq.peer_extra[k], _ = prepare(x.with_columns(day.alias("txtime"),
                                                             pl.lit("MCC").alias("merchantid")))
        if "mcc" in df.columns:
            mccs = sorted({str(m) for m in df.get_column("mcc").drop_nulls().unique().to_list()})
            dq.mcc = ", ".join(mccs)
        if peers.height:
            peers = peers.with_columns(("MCC " + pl.col("mcc").cast(pl.Utf8).fill_null("?")).alias("merchantid"))
            dq.mcc_peers, _ = prepare(peers)
    dq.missing_required = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if dq.missing_required:
        return df.head(0), dq

    # --- ids / categoricals --------------------------------------------------
    df = df.with_columns(pl.col("merchantid").cast(pl.Utf8).str.replace_all(",", "").str.strip_chars())
    if "transactionid" in df.columns:
        df = df.with_columns(pl.col("transactionid").cast(pl.Utf8).str.replace_all(",", "").str.strip_chars())
    upper_cols = ["paymentmode", "txstatus", "bankname", "cardtype", "cardcountry", "pg", "txmsg",
                  "display", "pgerrorcode", "upi_app", "upi_flow", "remitter_bank"]
    df = df.with_columns([
        pl.col(c).cast(pl.Utf8).str.strip_chars().str.to_uppercase().replace({"NAN": None, "NONE": None, "": None})
        for c in upper_cols if c in df.columns
    ])
    for c in ["cferrordescription", "error_source", "error_reason", "mcc"]:
        if c in df.columns:
            df = df.with_columns(pl.col(c).cast(pl.Utf8).str.strip_chars().replace({"": None}))

    # --- time ------------------------------------------------------------------
    df = df.with_columns(parse_txtime(pl.col("txtime")).alias("_t"))
    bad = df.filter(pl.col("_t").is_null())
    dq.unparsed_time_rows = bad.height
    dq.unparsed_time_samples = bad.get_column("txtime").cast(pl.Utf8).head(5).to_list()
    df = df.filter(pl.col("_t").is_not_null()).drop("txtime").rename({"_t": "txtime"})

    # --- duplicates (transaction-level data only) ------------------------------
    if "transactionid" in df.columns and "cnt" not in df.columns:
        before = df.height
        df = df.unique(subset=["transactionid"], keep="first", maintain_order=True)
        dq.duplicate_txn_rows = before - df.height

    # --- statuses ----------------------------------------------------------------
    st = df.group_by("txstatus").len()
    dq.unknown_statuses = {str(r["txstatus"]): int(r["len"]) for r in st.iter_rows(named=True)
                           if r["txstatus"] not in KNOWN_STATUSES}

    df = enrich(df)
    dq.rows_kept = df.height
    dq.transactions = int(df.get_column("w").sum()) if df.height else 0
    dq.aggregated = "cnt" in raw.columns or "cnt" in [c.strip().lower() for c in raw.columns]
    if df.height:
        dq.min_time = df.get_column("txtime").min()
        dq.max_time = df.get_column("txtime").max()
        for c in ["pg", "bankname", "paymentmode", "txmsg", "pgerrorcode", "amount"]:
            if c in df.columns:
                dq.null_share[c] = round(df.get_column(c).null_count() / df.height * 100, 2)
        _detect_partial_day(df, dq)
    return df, dq


def day_grain(df: pl.DataFrame) -> bool:
    """True when every txtime is midnight, i.e. the upload is aggregated per day (question 23625 v3)."""
    return df.height > 0 and int(df.select((pl.col("txtime").dt.time() != pl.time(0)).sum()).item()) == 0


def _detect_partial_day(df: pl.DataFrame, dq: DataQuality) -> None:
    """Flag the last day if its data stops early AND its volume is well below normal."""
    daily = df.group_by("Day").agg(pl.col("w").sum().alias("n"), pl.col("txtime").max().alias("last")).sort("Day")
    if daily.height < 3 or day_grain(df):  # day-level pulls carry no time of day to judge from
        return
    last = daily.row(-1, named=True)
    typical = daily.head(daily.height - 1).tail(7).get_column("n").median()
    last_t: datetime = last["last"]
    if last_t.hour < 23 and typical and last["n"] < 0.85 * typical:
        dq.partial_last_day = last["Day"]
        dq.partial_last_day_note = (
            f"{last['Day']:%d %b %Y} looks partial: data ends at {last_t:%H:%M} with {last['n']:,} txns "
            f"vs ~{int(typical):,} on a typical day. Day-level comparisons exclude it by default.")


def enrich(df: pl.DataFrame) -> pl.DataFrame:
    """Derived columns. Expects cleaned columns and a parsed `txtime` Datetime."""
    t = pl.col("txtime")
    week_start = t.dt.truncate("1w")  # Monday 00:00
    df = df.with_columns([
        t.dt.date().alias("Day"),
        t.dt.strftime("%Y-%m").alias("Month"),
        week_start.dt.date().alias("week_start"),
        (week_start.dt.strftime("%d-%m-%Y") + " to " + week_start.dt.offset_by("6d").dt.strftime("%d-%m-%Y")).alias("Week"),
        t.dt.strftime("%Y-%m-%d %H:00:00").alias("Hour"),
        t.dt.hour().alias("hour_of_day"),
        t.dt.strftime("%d-%b").alias("Display_Date"),
    ])

    # weight: 1 per transaction, or `cnt` for pre-aggregated pulls (see sql/sr_aggregated.sql)
    if "cnt" in df.columns:
        df = df.with_columns(pl.col("cnt").cast(pl.Utf8).str.replace_all(",", "").cast(pl.Int64, strict=False)
                             .fill_null(0).alias("w")).drop("cnt")
    else:
        df = df.with_columns(pl.lit(1, dtype=pl.Int64).alias("w"))

    # amount (Float64, strips currency symbols and thousands separators)
    if "amount" in df.columns:
        df = df.with_columns(pl.col("amount").cast(pl.Utf8).str.replace_all(r"[^\d.\-]", "")
                             .cast(pl.Float64, strict=False).fill_null(0.0))
    else:
        df = df.with_columns(pl.lit(0.0).alias("amount"))
    if "amount_category" not in df.columns:
        df = df.with_columns(
            pl.when(pl.col("amount") <= 1000).then(pl.lit("0-1k"))
            .when(pl.col("amount") <= 10000).then(pl.lit("1k-10k"))
            .when(pl.col("amount") <= 50000).then(pl.lit("10k-50k"))
            .when(pl.col("amount") <= 100000).then(pl.lit("50k-1L"))
            .when(pl.col("amount") <= 200000).then(pl.lit("1L-2L"))
            .otherwise(pl.lit(">2L")).alias("amount_category"))

    # status flags
    s = pl.col("txstatus")
    w = pl.col("w")
    df = df.with_columns([
        ((s == "SUCCESS").cast(pl.Int64) * w).alias("is_success"),
        ((s == "USER_DROPPED").cast(pl.Int64) * w).alias("is_userdrop"),
        ((s == "FAILED").cast(pl.Int64) * w).alias("is_failed"),
        (s.is_in(list(INCOMPLETE_STATUSES)).cast(pl.Int64) * w).alias("is_incomplete"),
    ])

    pm = pl.col("paymentmode")
    for c in ["bankname", "cardcountry", "cardnumber", "pg", "cardtype"]:
        if c not in df.columns:
            df = df.with_columns(pl.lit(None, dtype=pl.Utf8).alias(c))

    df = df.with_columns(
        pl.when(pm.str.contains("UPI")).then(pl.lit("UPI"))
        .when(pm.is_in(list(CARD_MODES)) | pm.str.contains("CARD")).then(pl.lit("CARDS"))
        .when(pm.str.contains("NET_BANKING|NETBANKING")).then(pl.lit("NET_BANKING"))
        .when(pm.str.contains("WALLET")).then(pl.lit("WALLET"))
        .when(pm.str.contains("PAY_LATER|PAYLATER|EMI")).then(pl.lit("PAY_LATER / EMI"))
        .otherwise(pl.lit("OTHER")).alias("mode_family"))

    bn = pl.col("bankname")
    df = df.with_columns(
        pl.when(bn.is_in(list(TIER_1_BANKS))).then(pl.lit("Tier 1 Bank")).otherwise(pl.lit("Tier 2 Bank")).alias("bank_tier"))

    # UPI handle / PSP app (cardnumber holds the VPA for UPI); cardnumber is dropped afterwards.
    # Aggregated pulls already provide upi_handle (the VPA never leaves the warehouse).
    if "upi_handle" not in df.columns:
        df = df.with_columns(pl.col("cardnumber").cast(pl.Utf8).str.extract(r"@(.*)", 1).str.to_lowercase().alias("upi_handle"))
    else:
        df = df.with_columns(pl.col("upi_handle").cast(pl.Utf8).str.strip_chars().str.to_lowercase())
    df = df.with_columns(pl.col("upi_handle").replace(PSP_MAP).alias("psp_app")).drop("cardnumber")
    if "upi_app" in df.columns:  # app name from transactionmetadata (keyid 3 'psp'), better than the handle
        df = df.with_columns(pl.coalesce([pl.col("upi_app").str.to_titlecase(), pl.col("psp_app")]).alias("psp_app"))

    cc = pl.col("cardcountry")
    geo = pl.when(cc.is_null()).then(pl.lit("UNKNOWN")).when(cc == "IN").then(pl.lit("DOMESTIC")).otherwise(pl.lit("IPG"))
    is_card = pm.is_in(list(CARD_MODES))
    # card-only attribute: null outside card traffic so it can't masquerade as a driver
    df = df.with_columns(pl.when(pl.col("mode_family") == "CARDS").then(geo).otherwise(None).alias("card_category"))
    geo_suffix = pl.when(cc.is_null()).then(pl.lit("_UNKNOWN_GEO")).when(cc == "IN").then(pl.lit("_DOMESTIC")).otherwise(pl.lit("_INTERNATIONAL"))
    df = df.with_columns(
        pl.when(pl.col("mode_family") == "UPI")
        .then(pl.lit("UPI_") + pl.col("upi_flow") if "upi_flow" in df.columns else
              pl.when(bn.is_null()).then(pl.lit("UPI_COLLECT"))
              .when(bn.str.to_lowercase().str.contains("qr")).then(pl.lit("UPI_QR")).otherwise(pl.lit("UPI_INTENT")))
        .when(is_card).then(pm + geo_suffix)
        .when(pm == "NET_BANKING").then(pl.when(bn.is_in(list(TIER_1_BANKS))).then(pl.lit("NB_TIER_1")).otherwise(pl.lit("NB_TIER_2")))
        .otherwise(pl.lit("OTHER")).alias("sub_category"))

    # failure taxonomy
    parts = [pl.col(c).cast(pl.Utf8).fill_null("") for c in ["pgerrorcode", "cferrordescription", "txmsg"] if c in df.columns]
    text = pl.concat_str(parts, separator=" | ") if parts else pl.lit("")
    df = df.with_columns(failure_category_expr(text, s).alias("failure_category"))

    # pre-computed metric helpers (same semantics as the original app)
    df = df.with_columns([
        pl.when(s == "SUCCESS").then(pl.col("amount")).otherwise(0.0).alias("success_amount"),
        ((s != "USER_DROPPED").cast(pl.Int64) * w).alias("nodrop_flag"),
        pl.col("is_success").alias("nodrop_success"),
    ])

    # Low-cardinality text -> Categorical for memory (sorting must cast back to Utf8)
    cat_cols = ["paymentmode", "txstatus", "bankname", "cardtype", "cardcountry", "pg", "display", "pgerrorcode",
                "upi_flow", "remitter_bank", "error_source", "error_reason",
                "mode_family", "bank_tier", "upi_handle", "psp_app", "card_category", "sub_category",
                "amount_category", "failure_category", "Month", "Week", "Hour", "Display_Date"]
    return df.with_columns([pl.col(c).cast(pl.Categorical) for c in cat_cols if c in df.columns])


def load(data: bytes | str) -> tuple[pl.DataFrame, DataQuality]:
    return prepare(read_csv(data))


def period_sort_key(tcol: str) -> pl.Expr:
    """Chronological sort key for a period column (Categorical labels don't sort by date)."""
    if tcol == "Week":
        return pl.col("Week").cast(pl.Utf8).str.slice(0, 10).str.to_date("%d-%m-%Y", strict=False)
    if tcol == "Day":
        return pl.col("Day")
    return pl.col(tcol).cast(pl.Utf8)
