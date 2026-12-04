"""Merchant SR report: new question-23625 format (row_type, MCC peers, UPI app/flow/remitter bank) and
the workbook layout. Counts in every failure table must add up to the mode's attempts."""
import io

import polars as pl
from openpyxl import load_workbook

from srlab.data import load
from srlab.failure_reasons import explain, upi_code
from srlab.reports.merchant_report import build_merchant_report

HDR = ("row_type,merchantid,mcc,txtime,txstatus,paymentmode,display,pg,bankname,cardtype,cardcountry,upi_flow,"
       "upi_app,remitter_bank,txmsg,pgerrorcode,cferrordescription,error_source,error_reason,amount_category,cnt,amount")
ROWS = [
    "MERCHANT,1,6211,2026-11-01T10:00:00,SUCCESS,UPI,UPI,AXISUPI,,,,INTENT,GOOGLE PAY,HDFC,,,,,,1k-10k,900,900000",
    "MERCHANT,1,6211,2026-11-01T10:00:00,USER_DROPPED,UPI,UPI,AXISUPI,,,,INTENT,,,User dropped,,,,,1k-10k,100,1",
    "MERCHANT,1,6211,2026-11-01T11:00:00,FAILED,UPI,UPI,AXISUPI,,,,COLLECT,PAYTM,SBIN,U69::COLLECT EXPIRED,U69,,customer,collect_request_expired,0-1k,60,1",
    "MERCHANT,1,6211,2026-11-02T11:00:00,USER_DROPPED,UPI,UPI,AXISUPI,,,,COLLECT,PAYTM,SBIN,U69::Expired,,,,,0-1k,10,1",
    "MERCHANT,1,6211,2026-11-02T11:00:00,SUCCESS,UPI,UPI,AXISUPI,,,,COLLECT,PAYTM,SBIN,,,,,,0-1k,140,1",
    "MERCHANT,1,6211,2026-11-02T12:00:00,FAILED,UPI,UPI,AXISUPI,,,,INTENT,PHONEPE,UTIB,U30::YE::DEBIT HAS BEEN FAILED,U30,,customer,remitter_account_blocked,0-1k,40,1",
    "MERCHANT,1,6211,2026-11-02T12:00:00,SUCCESS,CREDIT_CARD,Visa,HDFCFSS,HDFC BANK,VISA,IN,,,,,,,,,1k-10k,300,1",
    "MERCHANT,1,6211,2026-11-02T12:00:00,FAILED,CREDIT_CARD,Visa,HDFCFSS,HDFC BANK,VISA,IN,,,,FAILURE(NOT CAPTURED),51,,Customer,Insufficient funds,1k-10k,50,1",
    "MERCHANT,1,6211,2026-11-02T12:00:00,SUCCESS,NET_BANKING,NB,HDFCNB,HDFC BANK,,,,,,,,,,,1k-10k,80,1",
    "MERCHANT,1,6211,2026-11-02T12:00:00,FAILED,NET_BANKING,NB,HDFCNB,HDFC BANK,,,,,,SORRY YOU DO NOT HAVE SUFFICIENT FUNDS,,,,,1k-10k,20,1",
    "MCC_PEERS,,6211,2026-11-01T00:00:00,SUCCESS,UPI,,AXISUPI,,,,INTENT,,,,,,,,,800,1",
    "MCC_PEERS,,6211,2026-11-01T00:00:00,FAILED,UPI,,AXISUPI,,,,INTENT,,,,,,,,,200,1",
    "MCC_PEERS,,6211,2026-11-02T00:00:00,SUCCESS,CREDIT_CARD,,HDFCFSS,,VISA,IN,,,,,,,,,,700,1",
    "MCC_PEERS,,6211,2026-11-02T00:00:00,FAILED,CREDIT_CARD,,HDFCFSS,,VISA,IN,,,,,,,,,,300,1",
]


def _load():
    return load(("\n".join([HDR] + ROWS) + "\n").encode())


def test_new_format_splits_peers_and_keeps_counts():
    df, dq = _load()
    assert dq.transactions == 900 + 100 + 60 + 10 + 140 + 40 + 300 + 50 + 80 + 20
    assert dq.mcc == "6211"
    assert dq.mcc_peers is not None and int(dq.mcc_peers["w"].sum()) == 2000
    assert set(df.filter(pl.col("paymentmode") == "UPI")["sub_category"].cast(pl.Utf8).unique()) == {
        "UPI_INTENT", "UPI_COLLECT"}


def test_workbook_layout_and_totals():
    df, dq = _load()
    wb = load_workbook(io.BytesIO(build_merchant_report(df, dq.mcc_peers, dq.mcc, merchant_name="Test")))
    assert wb.sheetnames == ["Summary", "UPI", "Credit Card", "Net Banking", "Cards detailed failures", "MCC Avg SR"]
    for name, total in [("UPI", 1250), ("Credit Card", 350), ("Net Banking", 100)]:
        rows = [r for r in wb[name].iter_rows(values_only=True)]
        i = next(k for k, r in enumerate(rows) if str(r[0]).startswith("6. PAYMENT FAILURE ANALYSIS"))
        body = []
        for r in rows[i + 2:]:
            if r[0] is None or not isinstance(r[3], int):
                break
            body.append(r)
        assert sum(r[3] for r in body) == total, name
    txt = " ".join(str(c) for r in wb["UPI"].iter_rows(values_only=True) for c in r if c)
    assert "Collect request expired" in txt and "Customer account blocked or frozen" in txt
    rows = list(wb["UPI"].iter_rows(values_only=True))
    paytm = next(r for r in rows if r[0] == "Paytm")
    assert paytm[8] == 70 / 210  # 60 FAILED U69 + 10 USER_DROPPED 'U69::Expired' (Axis style)
    assert "more messages" not in txt and "more)" not in txt
    for title in ("3. PG-WISE SR", "5. AMOUNT BAND SR"):
        i = next(k for k, r in enumerate(rows) if r[0] == title)
        assert "Top failure reason" not in rows[i + 1] and "What it means / suggestion" not in rows[i + 1]
    assert "State Bank of India" in txt and "No bank recorded" in txt
    assert "Insufficient funds" in " ".join(str(c) for r in wb["Net Banking"].iter_rows(values_only=True) for c in r if c)
    mcc = {r[0]: r for r in wb["MCC Avg SR"].iter_rows(values_only=True) if r[0] in ("UPI", "Credit Card")}
    assert abs(mcc["UPI"][5] - 0.8) < 1e-9 and abs(mcc["Credit Card"][5] - 0.7) < 1e-9


def test_hide_pg_removes_pg_sections():
    df, dq = _load()
    wb = load_workbook(io.BytesIO(build_merchant_report(df, dq.mcc_peers, dq.mcc, hide_pg=True)))
    for ws in wb:
        assert not any(r[0] and "PG-WISE" in str(r[0]) for r in ws.iter_rows(values_only=True))
        assert not any(r[0] and "AND PG" in str(r[0]) for r in ws.iter_rows(values_only=True))


def test_old_format_and_demo_still_work(df):
    out = build_merchant_report(df)  # demo data: no MCC rows, no upi_app column
    wb = load_workbook(io.BytesIO(out))
    assert "UPI" in wb.sheetnames and "MCC Avg SR" in wb.sheetnames


def test_failure_codes():
    assert upi_code("U30::YE::DEBIT HAS BEEN FAILED", "U30") == "YE"
    assert upi_code("U69::COLLECT EXPIRED", None) == "U69"
    assert upi_code("NA::U69::Transaction fail", "U69") == "U69"
    assert upi_code("REQUEST_EXPIRED::REQUEST_EXPIRED", "REQUEST_EXPIRED") == "U69"
    assert upi_code("U69 :: 1 :: COLLECT EXPIRED", None) == "U69"
    assert explain(True, "Z9::INSUFFICIENT FUNDS", None, None, None, None)[0] == "Insufficient balance"
    assert explain(False, "x", None, "Customer did not enter OTP", "Customer", None)[0] == "OTP / 3DS not completed"


def test_card_with_unknown_bin_is_labelled_not_unknown():
    extra = "MERCHANT,1,6211,2026-11-02T12:00:00,SUCCESS,CREDIT_CARD,Visa,PAYNEXT3DS,,VISA,,,,,,,,,,1k-10k,7,1"
    df, dq = load(("\n".join([HDR] + ROWS + [extra]) + "\n").encode())
    wb = load_workbook(io.BytesIO(build_merchant_report(df, dq.mcc_peers, dq.mcc)))
    first = [r[0] for r in wb["Credit Card"].iter_rows(values_only=True) if r[0]]
    assert "UNKNOWN" not in first and "IPG" not in first
    assert "Country not known" in first
    assert "Issuer not known (card BIN not in our BIN list)" in first
    assert "No bank recorded" not in first


def test_card_pg_table_leaves_out_na_pg():
    extra = "MERCHANT,1,6211,2026-11-02T12:00:00,FAILED,CREDIT_CARD,Visa,N/A,HDFC BANK,VISA,IN,,,,,,,,,1k-10k,3,1"
    df, dq = load(("\n".join([HDR] + ROWS + [extra]) + "\n").encode())
    wb = load_workbook(io.BytesIO(build_merchant_report(df, dq.mcc_peers, dq.mcc)))
    rows = list(wb["Credit Card"].iter_rows(values_only=True))
    i = next(k for k, r in enumerate(rows) if str(r[0]).startswith("3. PG-WISE"))
    j = next(k for k, r in enumerate(rows) if str(r[0]).startswith("4. "))
    pg_cells = [str(r[0]).upper() for r in rows[i:j] if r[0]]
    assert not any(c in ("N/A", "NOT AVAILABLE") for c in pg_cells)
