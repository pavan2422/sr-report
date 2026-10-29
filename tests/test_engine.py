"""Correctness tests for srlab. Ground truth is planted in tests/make_fixture.py."""
import csv
import datetime as dt
from decimal import Decimal

import polars as pl
import pytest

from srlab.analysis.anomaly import detect, incidents
from srlab.analysis.compare import compare, two_prop_p
from srlab.analysis.drivers import explain
from srlab.analysis.narrative import summarize_change
from srlab.data import load
from srlab.metrics import summarize
from srlab.reports.excel import build_tables
from tests.conftest import INCIDENT_DAY


# ---------------------------------------------------------------- data quality
def test_data_quality_reports_dropped_and_duplicate_rows(loaded):
    df, dq = loaded
    assert dq.unparsed_time_rows == 5
    assert dq.duplicate_txn_rows == 1
    assert dq.rows_kept == dq.rows_read - 6 == df.height
    assert dq.partial_last_day == dt.date(2026, 10, 28)


def test_week_label_contains_its_own_days(df):
    # 18 Oct 2026 is a Sunday: it must sit in the Mon 12 - Sun 18 week, and the label must say so
    wk = df.filter(pl.col("Day") == dt.date(2026, 10, 18)).get_column("Week").cast(pl.Utf8).unique().to_list()
    assert wk == ["12-10-2026 to 18-10-2026"]
    spans = df.group_by(pl.col("Week").cast(pl.Utf8)).agg(pl.col("Day").min().alias("a"), pl.col("Day").max().alias("b"))
    for label, first, last in spans.iter_rows():
        start = dt.datetime.strptime(label[:10], "%d-%m-%Y").date()
        end = dt.datetime.strptime(label[-10:], "%d-%m-%Y").date()
        assert start.weekday() == 0 and (end - start).days == 6
        assert start <= first and last <= end, label


def test_card_geo_consistent_for_missing_country(df):
    cards = df.filter((pl.col("mode_family") == "CARDS") & pl.col("cardcountry").is_null())
    assert cards.height > 0
    assert cards.get_column("card_category").cast(pl.Utf8).unique().to_list() == ["UNKNOWN"]
    assert set(cards.get_column("sub_category").cast(pl.Utf8).unique().to_list()) <= {
        "CREDIT_CARD_UNKNOWN_GEO", "DEBIT_CARD_UNKNOWN_GEO"}
    # card attributes are blank outside card traffic
    assert df.filter(pl.col("mode_family") != "CARDS").get_column("card_category").null_count() == \
        df.filter(pl.col("mode_family") != "CARDS").height


def test_gmv_exact(fixture_path, df):
    # independent computation straight from the CSV with Decimal
    seen, total = set(), Decimal("0")
    with open(fixture_path) as f:
        for r in csv.DictReader(f):
            if r["txtime"] == "not a date" or r["transactionid"] in seen:
                continue
            seen.add(r["transactionid"])
            if r["txstatus"] == "SUCCESS":
                total += Decimal(r["amount"].replace(",", ""))
    assert abs(float(total) - df.get_column("success_amount").sum()) < 0.01


def test_sr_matches_hand_count(fixture_path, df):
    seen, n, s = set(), 0, 0
    with open(fixture_path) as f:
        for r in csv.DictReader(f):
            if r["txtime"] == "not a date" or r["transactionid"] in seen:
                continue
            seen.add(r["transactionid"])
            if r["pg"] == "PG_BETA" and r["paymentmode"] == "UPI":
                n += 1
                s += r["txstatus"] == "SUCCESS"
    row = summarize(df.filter(pl.col("mode_family") == "UPI"), ["pg"]).filter(pl.col("pg") == "PG_BETA").row(0, named=True)
    assert row["Volume"] == n
    assert row["SR (%)"] == round(s / n * 100, 2)


# ---------------------------------------------------------------- decomposition
@pytest.mark.parametrize("dims", [["pg"], ["sub_category"], ["merchantid", "pg"], ["bankname", "hour_of_day"]])
def test_decomposition_is_exact(incident_pair, dims):
    cur, prev = incident_pair
    t = compare(cur, prev, dims)
    delta = (cur["is_success"].sum() / cur.height - prev["is_success"].sum() / prev.height) * 100
    assert abs(t["Impact (pp)"].sum() - delta) < 0.01
    assert t["Vol curr"].sum() == cur.height and t["Vol prev"].sum() == prev.height


def test_decomposition_handles_new_and_vanished_segments(incident_pair):
    cur, prev = incident_pair
    cur = cur.with_columns(pl.when(pl.col("pg") == "PG_GAMMA").then(pl.lit("PG_NEW")).otherwise(pl.col("pg").cast(pl.Utf8)).alias("pg"))
    prev = prev.with_columns(pl.col("pg").cast(pl.Utf8))
    t = compare(cur, prev, ["pg"])
    delta = (cur["is_success"].sum() / cur.height - prev["is_success"].sum() / prev.height) * 100
    assert abs(t["Impact (pp)"].sum() - delta) < 0.01
    assert set(t["pg"].to_list()) == {"PG_ALPHA", "PG_BETA", "PG_GAMMA", "PG_NEW"}


def test_two_prop_p():
    assert two_prop_p(50, 100, 50, 100) == pytest.approx(1.0)
    assert two_prop_p(90, 100, 50, 100) < 1e-6


# ---------------------------------------------------------------- root cause
def test_driver_path_finds_planted_incident(incident_pair):
    cur, prev = incident_pair
    rep = explain(cur, prev)
    assert rep.delta_pp < -0.5
    path = [(s.dimension, s.segment) for s in rep.path]
    assert ("pg", "PG_BETA") in path
    assert ("sub_category", "UPI_COLLECT") in path
    segs = rep.hotspots.get_column("Segment").to_list()
    assert any("PG_BETA" in s and "UPI_COLLECT" in s for s in segs[:5])


def test_quiet_day_has_no_high_confidence_path(df):
    cur = df.filter(pl.col("Day") == dt.date(2026, 10, 25))
    prev = df.filter(pl.col("Day") == dt.date(2026, 10, 24))
    rep = explain(cur, prev)
    assert abs(rep.delta_pp) < 1.0
    assert len(rep.path) <= 1


def test_anomaly_detects_incident_window(df):
    hist = df.filter(pl.col("Day") <= INCIDENT_DAY)
    a = detect(hist, ["pg", "sub_category"], since=dt.datetime(2026, 10, 27))
    inc = incidents(a, ["pg", "sub_category"])
    top = inc.row(0, named=True)
    assert (top["pg"], top["sub_category"]) == ("PG_BETA", "UPI_COLLECT")
    assert top["Start"] == dt.datetime(2026, 10, 27, 14) and top["End"] == dt.datetime(2026, 10, 27, 19)
    assert top["SR %"] < 30 and top["Baseline SR %"] > 60


def test_narrative_mentions_the_cause(incident_pair):
    cur, prev = incident_pair
    txt = summarize_change(explain(cur, prev), cur, prev, "27 Oct", "26 Oct")
    assert "PG_BETA" in txt and "UPI_COLLECT" in txt and "U30" in txt


# ---------------------------------------------------------------- reports
def test_weekly_deltas_are_chronological(df):
    t = build_tables(df, "Week", "Weekly")["SR Weekly"]
    for _, g in t.groupby("merchantid"):
        starts = [dt.datetime.strptime(w[:10], "%d-%m-%Y") for w in g["Week"]]
        assert starts == sorted(starts)
        assert g["SR (%) Δ"].isna().iloc[0]
        assert g["SR (%) Δ"].iloc[1] == pytest.approx(g["SR (%)"].iloc[1] - g["SR (%)"].iloc[0], abs=0.011)
