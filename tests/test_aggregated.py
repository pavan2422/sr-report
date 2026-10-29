"""Pre-aggregated input (one row per hour x dimensions with a `cnt`) must give the same answers
as transaction-level input. This is what makes direct warehouse pulls feasible."""
import io

import polars as pl
import pytest

from srlab.analysis.compare import compare
from srlab.analysis.drivers import explain
from srlab.data import load, read_csv
from srlab.metrics import summarize
from srlab.reports.excel import build_tables
from tests.conftest import INCIDENT_DAY, PREV_DAY

DIMS = ["merchantid", "txstatus", "paymentmode", "pg", "bankname", "cardtype", "cardcountry", "upi_handle",
        "display", "txmsg", "pgerrorcode", "cferrordescription", "amount_category"]


@pytest.fixture(scope="module")
def agg_df(df):
    """Mimic sql/sr_aggregated.sql: group transaction rows by hour + dimensions."""
    g = (df.with_columns(pl.col("txtime").dt.truncate("1h"))
           .group_by(["txtime"] + DIMS)
           .agg(pl.len().alias("cnt"), pl.col("amount").sum().alias("amount")))
    g = g.with_columns([pl.col(c).cast(pl.Utf8) for c in g.columns])
    buf = io.BytesIO(); g.write_csv(buf); buf.seek(0)
    out, dq = load(buf.getvalue())
    assert dq.aggregated and dq.transactions == df.height
    return out


def test_aggregated_is_much_smaller(df, agg_df):
    assert agg_df.height < df.height


@pytest.mark.parametrize("dims", [["pg"], ["mode_family", "sub_category"], ["merchantid", "failure_category"]])
def test_summaries_identical(df, agg_df, dims):
    a = summarize(df, dims).sort(dims).with_columns([pl.col(d).cast(pl.Utf8) for d in dims])
    b = summarize(agg_df, dims).sort(dims).with_columns([pl.col(d).cast(pl.Utf8) for d in dims])
    for c in ["Volume", "Success", "Failed", "UserDrops", "SR (%)", "SR without User Drops (%)"]:
        assert a[c].cast(pl.Float64).to_list() == b[c].cast(pl.Float64).to_list(), c
    assert (a["GMV"] - b["GMV"]).abs().max() < 0.01


def test_compare_and_drivers_identical(df, agg_df):
    pick = lambda d, day: d.filter(pl.col("Day") == day)
    ra = explain(pick(df, INCIDENT_DAY), pick(df, PREV_DAY))
    rb = explain(pick(agg_df, INCIDENT_DAY), pick(agg_df, PREV_DAY))
    assert ra.delta_pp == pytest.approx(rb.delta_pp)
    assert [(s.dimension, s.segment) for s in ra.path] == [(s.dimension, s.segment) for s in rb.path]
    ta = compare(pick(df, INCIDENT_DAY), pick(df, PREV_DAY), ["pg", "sub_category"]).sort(["pg", "sub_category"])
    tb = compare(pick(agg_df, INCIDENT_DAY), pick(agg_df, PREV_DAY), ["pg", "sub_category"]).sort(["pg", "sub_category"])
    assert ta["Impact (pp)"].to_list() == pytest.approx(tb["Impact (pp)"].to_list())


def test_excel_tables_identical(df, agg_df):
    a = build_tables(df, "Day", "Daily")["SR by Paymode+PG"]
    b = build_tables(agg_df, "Day", "Daily")["SR by Paymode+PG"]
    k = ["merchantid", "paymentmode", "pg", "Day"]
    a = a.astype({c: str for c in k}).sort_values(k).reset_index(drop=True)
    b = b.astype({c: str for c in k}).sort_values(k).reset_index(drop=True)
    assert a["Volume"].tolist() == b["Volume"].tolist()
    assert a["SR (%)"].tolist() == b["SR (%)"].tolist()
