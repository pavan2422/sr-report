"""Pull SR data straight from Metabase (no manual SQL run / CSV download).

Two modes:
  * aggregated (default): runs sql/sr_aggregated.sql through Metabase's native-query export.
    Grouping happens in Redshift, so a 1.4M-transaction merchant-day comes back as ~7.5k rows in
    seconds. Any chunk that hits Metabase's 1,048,575-row export cap is split in half and re-run,
    so results are never silently truncated.
  * raw card: runs the existing saved question (card 23625, "SR REPORT DATA") with parameters,
    one day at a time. Kept for small, row-level pulls; truncation is detected and reported.

Auth: a Metabase session id (X-Metabase-Session) or an API key (X-API-KEY). Nothing is stored
on disk except the parquet cache of query RESULTS under ~/.srlab_cache (disable with cache_dir=None).

Network: metabase.cashfree.com is only reachable on the Cashfree network/VPN, so this works
when the app runs on your machine, not on Streamlit Community Cloud.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import pathlib
import re
import time
from dataclasses import dataclass, field

import polars as pl
import requests

EXPORT_ROW_CAP = 1_048_575
DEFAULT_URL = "https://metabase.cashfree.com"
DEFAULT_DB_ID = 45            # cashfree_warehouse_pg (Redshift)
DEFAULT_CARD_ID = 23625       # SR REPORT DATA
SQL_PATH = pathlib.Path(__file__).with_name("sr_aggregated.sql")
_MODE_RE = re.compile(r"^[A-Z0-9_]+$")


class MetabaseError(RuntimeError):
    pass


@dataclass
class PullLog:
    chunks: int = 0
    cached: int = 0
    splits: int = 0
    rows: int = 0
    seconds: float = 0.0
    truncated_chunks: list[str] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)


class MetabaseClient:
    def __init__(self, base_url: str = DEFAULT_URL, session_id: str | None = None, api_key: str | None = None,
                 timeout: int = 600):
        if not (session_id or api_key):
            raise ValueError("Provide a Metabase session id or API key.")
        self.base = base_url.rstrip("/")
        self.headers = {"X-Metabase-Session": session_id} if session_id else {"X-API-KEY": api_key}
        self.timeout = timeout

    # ------------------------------------------------------------------ basics
    def _post_csv(self, path: str, form: dict) -> bytes:
        r = requests.post(self.base + path, headers=self.headers, data=form, timeout=self.timeout)
        if r.status_code in (401, 403):
            raise MetabaseError(f"Metabase rejected the credentials ({r.status_code}). Session expired?")
        if r.status_code >= 400:
            raise MetabaseError(f"Metabase error {r.status_code}: {r.text[:300]}")
        body = r.content
        # Metabase returns HTTP 200 with a JSON error body when the query itself fails
        if body[:1] == b"{" and b'"error"' in body[:2000]:
            try:
                raise MetabaseError("Query failed: " + str(json.loads(body).get("error"))[:500])
            except ValueError:
                pass
        return body

    def whoami(self) -> dict:
        r = requests.get(self.base + "/api/user/current", headers=self.headers, timeout=30)
        if r.status_code != 200:
            raise MetabaseError(f"Cannot authenticate to Metabase ({r.status_code}).")
        j = r.json()
        return {"name": j.get("common_name"), "email": j.get("email")}

    def native_csv(self, sql: str, database_id: int = DEFAULT_DB_ID) -> bytes:
        q = {"database": database_id, "type": "native", "native": {"query": sql}}
        return self._post_csv("/api/dataset/csv", {"query": json.dumps(q)})

    def card_csv(self, card_id: int, parameters: list[dict]) -> bytes:
        return self._post_csv(f"/api/card/{card_id}/query/csv",
                              {"parameters": json.dumps(parameters), "format_rows": "false"})


# ---------------------------------------------------------------------- helpers
def _validate(merchant_ids, modes) -> tuple[list[int], list[str]]:
    mids = []
    for m in merchant_ids or []:
        s = str(m).replace(",", "").strip()
        if not s.isdigit():
            raise ValueError(f"Merchant id must be numeric: {m!r}")
        mids.append(int(s))
    ms = []
    for m in modes or []:
        s = str(m).strip().upper()
        if not _MODE_RE.match(s):
            raise ValueError(f"Invalid payment mode: {m!r}")
        ms.append(s)
    return mids, ms


def build_sql(start: dt.datetime, end: dt.datetime, merchant_ids=None, modes=None) -> str:
    mids, ms = _validate(merchant_ids, modes)
    return SQL_PATH.read_text().format(
        start=start.strftime("%Y-%m-%d %H:%M:%S"), end=end.strftime("%Y-%m-%d %H:%M:%S"),
        merchant_filter=f"AND merchantid IN ({', '.join(map(str, mids))})" if mids else "",
        mode_filter=("AND paymentmode IN (" + ", ".join(f"'{m}'" for m in ms) + ")") if ms else "",
    )


def _count_rows(csv_bytes: bytes) -> int:
    if not csv_bytes.strip():
        return 0
    return pl.read_csv(io.BytesIO(csv_bytes), infer_schema_length=0, columns=[0]).height


def _cache_path(cache_dir, key: str) -> pathlib.Path | None:
    if cache_dir is None:
        return None
    p = pathlib.Path(cache_dir).expanduser()
    p.mkdir(parents=True, exist_ok=True)
    return p / (hashlib.sha1(key.encode()).hexdigest()[:20] + ".parquet")


# ---------------------------------------------------------------------- pulls
def pull_aggregated(client: MetabaseClient, start: dt.date, end: dt.date, merchant_ids=None, modes=None,
                    database_id: int = DEFAULT_DB_ID, cache_dir: str | None = "~/.srlab_cache",
                    progress=None) -> tuple[pl.DataFrame, PullLog]:
    """Aggregated pull for [start, end] (inclusive dates), one day per query, auto-split on cap.

    Returns a text dataframe ready for srlab.data.prepare().
    """
    log = PullLog()
    t0 = time.time()
    frames: list[pl.DataFrame] = []
    days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
    today = dt.date.today()

    def run(a: dt.datetime, b: dt.datetime, depth: int = 0) -> list[pl.DataFrame]:
        sql = build_sql(a, b, merchant_ids, modes)
        cp = _cache_path(cache_dir, f"{database_id}|{sql}")
        cacheable = cp is not None and b.date() < today      # never cache days that are still changing
        def split():
            log.splits += 1
            mid = a + (b - a) / 2
            mid = mid.replace(minute=0, second=0, microsecond=0) if (b - a) > dt.timedelta(hours=2) else mid
            return run(a, mid, depth + 1) + run(mid, b, depth + 1)

        marker = cp.with_suffix(".split") if cp is not None else None
        if cacheable and marker.exists():          # known to exceed the cap: go straight to halves
            log.cached += 1
            return split()
        if cacheable and cp.exists():
            log.cached += 1
            return [pl.read_parquet(cp)]
        body = client.native_csv(sql, database_id)
        n = _count_rows(body)
        log.chunks += 1
        if n >= EXPORT_ROW_CAP:
            if b - a <= dt.timedelta(hours=1):
                log.truncated_chunks.append(f"{a:%Y-%m-%d %H:%M}")
            else:
                if cacheable:
                    marker.touch()
                return split()
        df = pl.read_csv(io.BytesIO(body), infer_schema_length=0) if n else pl.DataFrame()
        if cacheable and n:
            df.write_parquet(cp)
        return [df]

    for i, d in enumerate(days):
        a = dt.datetime.combine(d, dt.time())
        frames += run(a, a + dt.timedelta(days=1))
        if progress:
            progress((i + 1) / len(days), f"Pulled {d:%d %b %Y}")
    frames = [f for f in frames if f.height]
    out = pl.concat(frames, how="diagonal_relaxed") if frames else pl.DataFrame()
    log.rows = out.height
    log.seconds = round(time.time() - t0, 1)
    if log.truncated_chunks:
        log.messages.append("Some single hours still exceeded Metabase's export cap and are INCOMPLETE: "
                            + ", ".join(log.truncated_chunks))
    return out, log


def pull_card_rows(client: MetabaseClient, start: dt.date, end: dt.date, merchant_ids=None, modes=None,
                   card_id: int = DEFAULT_CARD_ID, progress=None) -> tuple[pl.DataFrame, PullLog]:
    """Row-level pull through the existing saved question, one day per request.

    The card filters `txtime <= {{end_date}}` (midnight), so each request asks for [d, d+1] and the
    rows are trimmed to day d locally.
    """
    mids, ms = _validate(merchant_ids, modes)
    log = PullLog()
    t0 = time.time()
    frames = []
    days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
    for i, d in enumerate(days):
        params = [
            {"type": "date/single", "target": ["variable", ["template-tag", "start_date"]], "value": d.isoformat()},
            {"type": "date/single", "target": ["variable", ["template-tag", "end_date"]],
             "value": (d + dt.timedelta(days=1)).isoformat()},
        ]
        if mids:
            params.append({"type": "number/=", "target": ["dimension", ["template-tag", "merchantid"]], "value": mids})
        if ms:
            params.append({"type": "string/=", "target": ["dimension", ["template-tag", "paymentmode"]], "value": ms})
        body = client.card_csv(card_id, params)
        n = _count_rows(body)
        log.chunks += 1
        if n >= EXPORT_ROW_CAP:
            log.truncated_chunks.append(f"{d:%Y-%m-%d}")
        if n:
            df = pl.read_csv(io.BytesIO(body), infer_schema_length=0)
            df = df.filter(pl.col("txtime").str.slice(0, 10) == d.isoformat())
            frames.append(df)
        if progress:
            progress((i + 1) / len(days), f"Pulled {d:%d %b %Y}")
    out = pl.concat(frames, how="diagonal_relaxed") if frames else pl.DataFrame()
    log.rows = out.height
    log.seconds = round(time.time() - t0, 1)
    if log.truncated_chunks:
        log.messages.append("Row-level export hit Metabase's 1,048,575-row cap (data is INCOMPLETE) on: "
                            + ", ".join(log.truncated_chunks) + ". Use the aggregated pull instead.")
    return out, log
