"""Generate a synthetic, Metabase-shaped SR dataset with planted incidents (demo + tests).

Planted ground truth (used by tests/test_engine.py):
  * Last full day (D-1): PG "PG_BETA" UPI collect traffic suffers bank-side
    failures ("U30") between 14:00 and 18:59 -> SR on that slice collapses.
  * Last full day: card volume share rises (mix shift) with no rate change.
  * Final day (D) is partial: data stops at 11:59.
  * A handful of rows have unparseable txtime and a duplicated transactionid.

Output format mimics a formatted Metabase CSV export ("October 27, 2026, 2:05 PM",
merchant IDs with Indian digit grouping, amounts with thousands separators).
"""
from __future__ import annotations

import csv
import random
import sys
from datetime import datetime, timedelta

SEED = 7
START = datetime(2026, 10, 14)
N_DAYS = 14                     # 14 full days + 1 partial day
BASE_PER_DAY = 20000

MERCHANTS = [604088, 966649, 939803]
PGS = ["PG_ALPHA", "PG_BETA", "PG_GAMMA"]
BANKS = ["HDFC BANK", "ICICI BANK", "STATE BANK OF INDIA", "AXIS BANK", "CANARA BANK", "FEDERAL BANK"]
VPA_HANDLES = ["ybl", "okaxis", "oksbi", "paytm", "ibl", "axl"]
CARD_NETS = ["VISA", "MASTERCARD", "RUPAY"]

FAIL_MSGS = {
    "UPI": [("U30 Debit has failed", "U30"), ("ZM Invalid MPIN", "ZM"), ("Z9 Insufficient funds", "Z9")],
    "CARD": [("Do not honour", "05"), ("Insufficient funds", "51"), ("Authentication failed", "AUTHN")],
    "NET_BANKING": [("Bank server unavailable", "BNK_DOWN"), ("Transaction timed out", "TIMEOUT")],
}


def fmt_time(t: datetime) -> str:
    h = t.hour % 12 or 12
    return f"{t.strftime('%B')} {t.day}, {t.year}, {h}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"


def fmt_mid(m: int) -> str:
    s = str(m)
    return f"{s[:-5]},{s[-5:-3]},{s[-3:]}" if len(s) > 5 else s


def gen(path: str, base_per_day: int = BASE_PER_DAY, dirty: bool = True) -> None:
    rnd = random.Random(SEED)
    rows = []
    txid = 7_000_000_000
    incident_day = START + timedelta(days=N_DAYS - 1)
    partial_day = START + timedelta(days=N_DAYS)

    for d in range(N_DAYS + 1):
        day = START + timedelta(days=d)
        n = base_per_day + rnd.randint(-200, 200)
        card_share = 0.25
        if day == incident_day:
            card_share = 0.33                     # mix shift
        if day == partial_day:
            n = n // 2
        for _ in range(n):
            if day == partial_day:
                t = day + timedelta(minutes=rnd.randint(0, 12 * 60 - 1))
            else:
                t = day + timedelta(minutes=rnd.randint(0, 24 * 60 - 1))
            r = rnd.random()
            if r < card_share:
                mode = rnd.choice(["CREDIT_CARD", "DEBIT_CARD"])
            elif r < card_share + 0.08:
                mode = "NET_BANKING"
            else:
                mode = "UPI"
            pg = rnd.choices(PGS, weights=[0.45, 0.35, 0.20])[0]
            mid = rnd.choices(MERCHANTS, weights=[0.5, 0.3, 0.2])[0]
            amount = round(rnd.lognormvariate(6.5, 1.2), 2)
            bank, cardtype, country, cardnumber, display = "", "", "", "", mode
            if mode == "UPI":
                intent = rnd.random() < 0.6
                bank = rnd.choice(BANKS) if intent else ""
                cardnumber = f"user{rnd.randint(1, 99999)}@{rnd.choice(VPA_HANDLES)}"
                fam = "UPI"
                base_sr, ud = (0.88, 0.06) if intent else (0.70, 0.18)
            elif mode == "NET_BANKING":
                bank = rnd.choice(BANKS)
                fam = "NET_BANKING"
                base_sr, ud = 0.80, 0.10
            else:
                bank = rnd.choice(BANKS)
                cardtype = rnd.choice(CARD_NETS)
                country = "IN" if rnd.random() < 0.93 else rnd.choice(["US", "GB", ""])
                cardnumber = f"XXXXXXXXXXXX{rnd.randint(1000, 9999)}"
                fam = "CARD"
                base_sr, ud = 0.75, 0.08

            # planted incident: PG_BETA + UPI collect + 14:00-18:59 on incident day
            incident = (day == incident_day and pg == "PG_BETA" and mode == "UPI"
                        and not bank and 14 <= t.hour <= 18)
            if incident:
                base_sr, ud = 0.20, 0.10

            x = rnd.random()
            if x < base_sr:
                status, msg, code = "SUCCESS", "Transaction Successful", ""
            elif x < base_sr + ud:
                status, msg, code = "USER_DROPPED", "User dropped and did not complete the transaction", ""
            elif x < base_sr + ud + 0.01:
                status, msg, code = "PENDING", "Transaction pending", ""
            else:
                status = "FAILED"
                msg, code = ("U30 Debit has failed", "U30") if incident else rnd.choice(FAIL_MSGS[fam])

            txid += 1
            rows.append({
                "merchantid": fmt_mid(mid), "transactionid": str(txid), "txtime": fmt_time(t),
                "txstatus": status, "paymentmode": mode, "amount": f"{amount:,.2f}",
                "bankname": bank, "cardtype": cardtype, "cardcountry": country, "pg": pg,
                "txmsg": msg, "cardnumber": cardnumber, "sessionid": f"S{txid // 2}",
                "display": display, "cferrordescription": msg if status == "FAILED" else "",
                "pgerrorcode": code,
            })

    # dirty rows: unparseable time + duplicate transaction id
    for i in range(5 if dirty else 0):
        bad = dict(rows[i]); bad["txtime"] = "not a date"; bad["transactionid"] = f"BAD{i}"
        rows.append(bad)
    if dirty:
        rows.append(dict(rows[100]))

    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def demo_bytes(base_per_day: int = 15000) -> bytes:
    """Synthetic dataset as CSV bytes (for the app's demo source)."""
    import os
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".csv")
    os.close(fd)
    try:
        gen(path, base_per_day=base_per_day)
        with open(path, "rb") as f:
            return f.read()
    finally:
        os.remove(path)


if __name__ == "__main__":
    gen(sys.argv[1] if len(sys.argv) > 1 else "tests/fixture.csv")
