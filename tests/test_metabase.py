"""Connector logic with a fake Metabase (no network)."""
import datetime as dt
import io
import json
import re

import polars as pl
import pytest

from srlab.sources import metabase as mb


class FakeResp:
    def __init__(self, body: bytes, status=200):
        self.content, self.status_code, self.text = body, status, body.decode()[:300]


def _csv(n, start="2026-10-27T00:00:00"):
    df = pl.DataFrame({"merchantid": ["1"] * n, "txtime": [start] * n, "txstatus": ["SUCCESS"] * n,
                       "paymentmode": ["UPI"] * n, "cnt": ["2"] * n, "amount": ["10.0"] * n})
    b = io.BytesIO(); df.write_csv(b); return b.getvalue()


@pytest.fixture
def client():
    return mb.MetabaseClient("https://mb.example", session_id="x")


def test_validation_blocks_injection():
    with pytest.raises(ValueError):
        mb.build_sql(dt.datetime(2026, 10, 1), dt.datetime(2026, 10, 2), merchant_ids=["1; DROP TABLE x"])
    with pytest.raises(ValueError):
        mb.build_sql(dt.datetime(2026, 10, 1), dt.datetime(2026, 10, 2), modes=["UPI' OR '1'='1"])
    sql = mb.build_sql(dt.datetime(2026, 10, 1), dt.datetime(2026, 10, 2), merchant_ids=["6,04,088"], modes=["upi"])
    assert "AND merchantid IN (604088)" in sql and "AND paymentmode IN ('UPI')" in sql
    assert "txtime >= '2026-10-01 00:00:00' AND txtime < '2026-10-02 00:00:00'" in sql


def test_aggregated_pull_splits_when_cap_hit(monkeypatch, client, tmp_path):
    calls = []
    monkeypatch.setattr(mb, "EXPORT_ROW_CAP", 10)

    def fake_post(url, headers, data, timeout):
        sql = json.loads(data["query"])["native"]["query"]
        a, b = re.findall(r"'(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)'", sql)[:2]
        hours = (dt.datetime.fromisoformat(b) - dt.datetime.fromisoformat(a)).total_seconds() / 3600
        calls.append(hours)
        return FakeResp(_csv(10 if hours > 6 else 3))   # cap hit for chunks longer than 6h
    monkeypatch.setattr(mb.requests, "post", fake_post)

    df, log = mb.pull_aggregated(client, dt.date(2026, 10, 27), dt.date(2026, 10, 27), cache_dir=str(tmp_path))
    assert calls[0] == 24 and log.splits >= 1 and not log.truncated_chunks
    assert df.height == 3 * len([h for h in calls if h <= 6])
    # second run is served from cache (past day)
    calls.clear()
    df2, log2 = mb.pull_aggregated(client, dt.date(2026, 10, 27), dt.date(2026, 10, 27), cache_dir=str(tmp_path))
    assert calls == [] and log2.cached >= 1 and df2.height == df.height


def test_aggregated_result_loads_into_engine(monkeypatch, client):
    monkeypatch.setattr(mb.requests, "post", lambda *a, **k: FakeResp(_csv(4)))
    raw, _ = mb.pull_aggregated(client, dt.date(2026, 10, 27), dt.date(2026, 10, 27), cache_dir=None)
    from srlab.data import prepare
    df, dq = prepare(raw)
    assert dq.aggregated and dq.transactions == 8 and df.get_column("is_success").sum() == 8


def test_card_pull_trims_to_requested_day_and_flags_cap(monkeypatch, client):
    monkeypatch.setattr(mb, "EXPORT_ROW_CAP", 3)
    body = ("merchantid,txtime,txstatus,paymentmode\n" + "1,2026-10-27T10:00:00,SUCCESS,UPI\n" * 2
            + "1,2026-10-28T00:00:00,SUCCESS,UPI\n").encode()
    sent = []
    def fake_post(url, headers, data, timeout):
        sent.append(json.loads(data["parameters"])); return FakeResp(body)
    monkeypatch.setattr(mb.requests, "post", fake_post)
    df, log = mb.pull_card_rows(client, dt.date(2026, 10, 27), dt.date(2026, 10, 27), merchant_ids=[1])
    assert df.height == 2 and log.truncated_chunks == ["2026-10-27"]
    vals = {p["target"][1][1]: p["value"] for p in sent[0]}
    assert vals == {"start_date": "2026-10-27", "end_date": "2026-10-28", "merchantid": [1]}


def test_query_error_surfaces(monkeypatch, client):
    monkeypatch.setattr(mb.requests, "post", lambda *a, **k: FakeResp(b'{"error": "relation does not exist"}'))
    with pytest.raises(mb.MetabaseError, match="relation does not exist"):
        client.native_csv("select 1")
