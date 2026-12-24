"""The report must explain the uploaded numbers: every sentence is computed, and says nothing the data does not show."""
import io
import re

from openpyxl import load_workbook

from srlab.data import load
from srlab.reports.merchant_report import build_merchant_report

COLS = ("row_type,merchantid,mcc,txtime,txstatus,paymentmode,display,pg,bankname,cardtype,cardcountry,upi_flow,"
        "upi_app,remitter_bank,txmsg,pgerrorcode,cferrordescription,error_source,error_reason,amount_category,cnt,amount").split(",")
BASE = dict(row_type="MERCHANT", merchantid=1, mcc=5691, txtime="2026-11-01T00:00:00", txstatus="SUCCESS", paymentmode="UPI",
            amount_category="1k-10k", amount=1)


def row(cnt, **k):
    r = {**BASE, **k, "cnt": cnt}
    if r["row_type"].startswith("MCC_PEERS"):
        r["merchantid"] = ""
    return ",".join(str(r.get(c, "")) for c in COLS)


def build(rows, **kw):
    df, dq = load(("\n".join([",".join(COLS)] + rows) + "\n").encode())
    wb = load_workbook(io.BytesIO(build_merchant_report(df, dq.mcc_peers, dq.mcc, extra=dq.peer_extra, **kw)))
    return wb, df, dq


def rows_of(ws):
    return [r for r in ws.iter_rows(values_only=True) if r[0] is not None]


def text(wb):
    return "\n".join(str(c) for ws in wb for r in ws.iter_rows(values_only=True) for c in r if c is not None)


UPI = dict(pg="CFNSDLUPI", upi_flow="INTENT")
INTENT_COLLECT = [
    row(5400, **UPI, upi_app="GOOGLE PAY", remitter_bank="HDFC"),
    row(400, **UPI, upi_app="PHONEPE", remitter_bank="SBIN"),
    row(3700, **UPI, txstatus="USER_DROPPED", txmsg="User dropped"),
    row(500, **UPI, txstatus="FAILED", upi_app="PHONEPE", remitter_bank="SBIN", txmsg="U30::Z9::DEBIT HAS BEEN FAILED", pgerrorcode="U30"),
    row(700, pg="CFNSDLUPI", upi_flow="COLLECT", upi_app="GOOGLE PAY", remitter_bank="HDFC"),
    row(300, pg="CFNSDLUPI", upi_flow="COLLECT", upi_app="GOOGLE PAY", txstatus="FAILED", txmsg="U69::COLLECT EXPIRED", pgerrorcode="U69"),
]


def test_collect_above_intent_is_not_called_lower():
    """Collect 70% against intent 58%: the note must say above, and that it turns around without user drops."""
    wb, *_ = build(INTENT_COLLECT)
    r = next(r for r in rows_of(wb["UPI"]) if r[0] == "Collect")
    note = r[-1] or next(c for c in reversed(r) if c)
    assert r[3] == 0.7 and "12.0 pp above" in note
    assert "Once user drops are set aside it is lower" in note and "collect request expired (30.0%" in note
    assert "often" not in note and "usually" not in note


def test_app_is_compared_with_known_apps_only():
    """User drops carry no app, so they must not be the 'other apps', and nothing is claimed about when they left."""
    wb, *_ = build(INTENT_COLLECT)
    r = {x[0]: x for x in rows_of(wb["UPI"])}
    assert "below the other apps (95.3%)" in str(r["PhonePe"][-1] or r["PhonePe"])     # 6,100 / 6,400 on Google Pay
    assert "App not recorded" in r and "cannot say whether they opened an app" in str(r["App not recorded"])
    assert "before choosing" not in text(wb) and "before a UPI app" not in text(wb)


def test_peer_collect_expiry_counts_collect_rows_only():
    col = dict(pg="CFNSDLUPI", upi_flow="COLLECT")
    peers = [row(1000, row_type="MCC_PEERS", **UPI), row(1000, row_type="MCC_PEERS", **col)]
    fail = dict(row_type="MCC_PEERS_FAIL", amount_category="")

    def rows(day):
        bad = dict(fail, txtime=day, txstatus="FAILED", txmsg="U69::EXPIRED")
        return [row(900, **bad, **UPI), row(100, **UPI, **dict(fail, txtime=day)), row(50, **bad, **col), row(450, **col, **dict(fail, txtime=day))]
    wb, *_ = build(INTENT_COLLECT + peers + rows("2026-11-01T00:00:00"))
    assert "30.0% of this merchant's collect requests expired (10.0% at MCC peers)" in text(wb)
    # a long range: the peer failure rows cover its last days only, and the report says so
    late = row(100, **UPI, upi_app="PHONEPE", txtime="2026-11-20T00:00:00")
    wb, *_ = build(INTENT_COLLECT + peers + [late] + rows("2026-11-11T00:00:00"))
    assert "(10.0% at MCC peers in the last 10 days)" in text(wb)


def test_peer_summary_rows_never_count_as_merchant_rows():
    peers = [row(1000, row_type="MCC_PEERS", **UPI)] + [
        row(500, row_type="MCC_PEERS_MID", txtime="", txstatus="", amount=a, amount_category="") for a in (100, 200, 300, 400, 450)]
    wb, df, dq = build(INTENT_COLLECT + peers)
    assert int(df["w"].sum()) == 11000 and len(dq.peer_extra["mid"]) == 5
    assert "Of the 5 merchants there with at least 200 UPI attempts, 3 have a higher SR; the middle one is at 60.0%." in text(wb)


CARD = dict(paymentmode="DEBIT_CARD", display="Visa", cardtype="VISA", amount_category="0-1k")


def test_foreign_card_burst_is_told_first():
    rows = [row(5, **CARD, pg="PAYNEXT3DS", bankname=f"BANK {i}", cardcountry="US", txtime=f"2026-11-0{d}T00:00:00", txstatus="FAILED",
                txmsg="Declined") for i in range(25) for d in (5, 6, 7) for _ in range(4)]
    rows += [row(40, **CARD, pg="HDFCFSS", bankname="HDFC BANK", cardcountry="IN", txtime=f"2026-11-0{d}T00:00:00") for d in range(1, 8)]
    wb, *_ = build(rows)
    t = [r[0] for r in rows_of(wb["Debit Card"]) if str(r[0]).startswith("•")]
    assert "issued outside India, where SR is 0.0%" in t[1] and "from 05 Nov" in t[1] and "suggests automated card testing" in t[1]
    assert not any("What pulls SR down most" in x for x in t)


NB = dict(paymentmode="NET_BANKING", display="NB")


def test_route_with_no_success_is_a_setup_question():
    rows = [row(278, **NB, pg="KOTAKNBV2", bankname="KOTAK BANK", txstatus="FAILED", txmsg="Transaction Failed",
                error_source="bank", error_reason="bank_decline"),
            row(900, **NB, pg="HDFCNB", bankname="HDFC BANK"),
            row(100, **NB, pg="HDFCNB", bankname="HDFC BANK", txstatus="USER_DROPPED", txmsg="User dropped")]
    peers = [row(300, row_type="MCC_PEERS", **NB, pg="KOTAKNBV2"),
             row(100, row_type="MCC_PEERS", **NB, pg="KOTAKNBV2", txstatus="FAILED")]
    wb, *_ = build(rows + peers)
    t = text(wb)
    assert "None of the 278 KOTAKNBV2 attempts succeeded" in t and "MCC peers get 75.0% on the same PG" in t
    hidden, *_ = build(rows + peers, hide_pg=True)
    assert "KOTAKNBV2" not in text(hidden) and "HDFCNB" not in text(hidden)


def test_pg_gap_that_is_only_user_drops_is_said_so():
    rows = []
    for pg, ok, drop in (("CFNSDLUPI", 8000, 1600), ("AIRTELUPI", 7400, 2230)):
        rows += [row(ok, pg=pg, upi_flow="INTENT", upi_app="GOOGLE PAY"),
                 row(drop, pg=pg, upi_flow="INTENT", txstatus="USER_DROPPED", txmsg="User dropped"),
                 row(10000 - ok - drop, pg=pg, upi_flow="INTENT", upi_app="GOOGLE PAY", txstatus="FAILED",
                     txmsg="U30::Z9::DEBIT HAS BEEN FAILED", pgerrorcode="U30")]
    wb, *_ = build(rows)
    assert "On intent, CFNSDLUPI gets 80.0% against 74.0% on AIRTELUPI. Without user drops they are close" in text(wb)


def test_pg_without_drop_status_is_flagged_and_na_pg_is_left_out():
    c = dict(CARD, amount_category="1k-10k", bankname="HDFC BANK", cardcountry="IN")
    rows = [row(850, **c, pg="JIOPAY"), row(150, **c, pg="JIOPAY", txstatus="FAILED", txmsg="Declined"),
            row(850, **c, pg="CYBS"), row(100, **c, pg="CYBS", txstatus="USER_DROPPED", txmsg="User dropped"),
            row(50, **c, pg="CYBS", txstatus="FAILED", txmsg="Declined"), row(30, **c, pg="N/A", txstatus="FAILED", txmsg="Declined")]
    wb, *_ = build(rows + [row(500, row_type="MCC_PEERS", **c, pg="JIOPAY"), row(500, row_type="MCC_PEERS", **c, pg="N/A")])
    t = text(wb)
    assert "JIOPAY records no user drops" in t and "/ N/A" not in t


def test_wording_rules():
    wb, *_ = build(INTENT_COLLECT)
    t = text(wb)
    for m in re.finditer(r"confirmed|proven", t):
        assert t[max(0, m.start() - 4):m.start()].endswith(" be "), t[m.start() - 60:m.end()]     # "to be confirmed after a trial"
    for bad in ("In line with the average", "We check", "more messages", "INIT_FAILED", "walkaway"):
        assert bad not in t, bad


def test_foreign_cards_without_a_burst_are_not_called_card_testing():
    rows = [row(15, **dict(CARD, amount_category="1k-10k"), pg="PAYNEXT3DS", bankname=f"BANK {i}", cardcountry="US",
                txtime=f"2026-11-0{d}T00:00:00", **k) for i in range(8) for d in range(1, 6)
            for k in ([{}] if i == 0 else [dict(txstatus="FAILED", txmsg="Declined")])]
    rows += [row(40, **CARD, pg="HDFCFSS", bankname="HDFC BANK", cardcountry="IN", txtime=f"2026-11-0{d}T00:00:00") for d in range(1, 6)]
    rows = [r.replace(",15,", ",5,") if ",SUCCESS," in r and "BANK 0" in r else r for r in rows]
    t = text(build(rows)[0])
    assert "issued outside India" in t and "card testing" not in t and "does not show whether they are real customers" in t


def test_routing_change_that_did_better_is_not_blamed_for_the_fall():
    c = dict(CARD, amount_category="1k-10k", bankname="HDFC BANK", cardcountry="IN")
    rows = []
    for d in range(1, 9):
        day, late = f"2026-11-0{d}T00:00:00", d >= 5
        rows += [row(500 if late else 800, **c, pg="OLDPG", txtime=day),
                 row(300 if late else 200, **c, pg="OLDPG", txtime=day, txstatus="FAILED", txmsg="Declined")]
        rows += [row(190, **c, pg="NEWPG", txtime=day), row(10, **c, pg="NEWPG", txtime=day, txstatus="FAILED", txmsg="Declined")] if late else []
    t = text(build(rows)[0])
    assert "NEWPG went from 0% to 20%" in t and "unlikely to be the reason for the fall" in t and "Going back" not in t


def test_expired_collects_recorded_as_drops_are_explained_in_the_row():
    extra = row(100, pg="AXISUPI", upi_flow="COLLECT", upi_app="GOOGLE PAY", txstatus="USER_DROPPED", txmsg="U69::EXPIRED")
    wb, *_ = build(INTENT_COLLECT + [extra])
    r = next(r for r in rows_of(wb["UPI"]) if r[0] == "Collect")
    assert "All of the 100 user drops here are collect requests that expired" in " ".join(str(c) for c in r)
