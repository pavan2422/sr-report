"""Merchant SR report: one workbook, same layout for every mode (UPI, credit, debit, prepaid card, net banking).

Sheets: Summary | one sheet per mode | Cards detailed failures | MCC Avg SR.
Mode sheet: What this data says, 1 Top-level view, 1b Where the unsuccessful attempts sit, 2 Flow and app (UPI) or
network and card origin (cards), 3 PG-wise SR, 4 Bank SR, 5 Amount band SR, 6 Payment failure analysis, 7+ trends.
Every explanation is worked out from the uploaded rows by insights.Ctx. Never add a fixed sentence that assumes a
direction or a cause: if the data does not show it, say so.
SR = success / all attempts (INIT_FAILED never in the data). SR excl. user drops = success / (attempts - user drops).
"""
from __future__ import annotations

import io

import polars as pl
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from ..failure_reasons import IFSC_BANKS, UPI_CODES, explain, is_collect_expiry
from ..insights import Ctx, differs, p1, plain, pp

MODES = ["UPI", "Credit Card", "Debit Card", "Prepaid Card", "Net Banking"]
MIN_N = 100          # below this many attempts a segment note says "small sample"
GAP_PP = 5.0         # a segment this many pp below the mode average gets flagged
TOP_ROWS = 15
APP_NAMES = {"GOOGLE PAY": "Google Pay", "PHONEPE": "PhonePe", "PAYTM": "Paytm", "BHIM": "BHIM",
             "ICICI IMOBILE": "ICICI iMobile", "OTHER": "Other / unidentified apps", "AMAZON PAY": "Amazon Pay",
             "CRED": "CRED", "PAYZAPP": "PayZapp", "NAVI": "Navi", "SUPER.MONEY": "super.money",
             "WHATSAPP": "WhatsApp Pay", "MOBIKWIK": "MobiKwik", "SBI PAY": "SBI Pay"}
NO_BANK = "No bank recorded"
FLOW_NAMES = {"INTENT": "Intent", "QR": "QR", "COLLECT": "Collect"}
NOT_SENT = "Bank not sent by PG: "
BIN_UNKNOWN = "Issuer not known (card BIN not in our BIN list)"


def _is_spec(c):   # polars: rows that are not a real bank (always shown last, with a note)
    return c.cast(pl.Utf8).str.starts_with("Bank not ") | (c.cast(pl.Utf8) == BIN_UNKNOWN)

UD_LABEL = "Customer dropped (did not complete)"
UD_TEXT = ("Customer started the payment but did not finish it. We have no information on why: the system only "
           "records that the customer did not complete.")
UD_SUGGEST = "The merchant's checkout analytics may show the step where these customers leave."


# ------------------------------------------------------------------------------------------------ data helpers
def report_mode_expr() -> pl.Expr:
    pm = pl.col("paymentmode").cast(pl.Utf8)
    return (pl.when(pm.str.contains("SBC")).then(pl.lit("Subscription / mandate"))
            .when(pm.str.contains("UPI")).then(pl.lit("UPI"))
            .when(pm.str.starts_with("CREDIT_CARD")).then(pl.lit("Credit Card"))
            .when(pm == "DEBIT_CARD").then(pl.lit("Debit Card"))
            .when(pm == "PREPAID_CARD").then(pl.lit("Prepaid Card"))
            .when(pm == "NET_BANKING").then(pl.lit("Net Banking"))
            .otherwise(pl.lit("Other modes")))


def _col(df: pl.DataFrame, c: str) -> pl.Expr:
    return pl.col(c).cast(pl.Utf8) if c in df.columns else pl.lit(None, dtype=pl.Utf8)


def add_failure_labels(df: pl.DataFrame) -> pl.DataFrame:
    """Adds fail_label / fail_meaning / fail_side / fail_suggest (null for SUCCESS rows)."""
    sig_cols = ["txmsg", "pgerrorcode", "error_reason", "error_source", "cferrordescription"]
    d = df.with_columns([_col(df, c).alias(f"_{c}") for c in sig_cols] +
                        [_col(df, "flow_seg").alias("_flow"), (pl.col("rmode") == "UPI").alias("_upi"), pl.col("txstatus").cast(pl.Utf8).alias("_st")])
    keys = ["_upi", "_st", "_flow"] + [f"_{c}" for c in sig_cols]
    sigs = d.filter(pl.col("_st") != "SUCCESS").select(keys).unique()
    out = []
    for r in sigs.iter_rows(named=True):
        if r["_st"] == "USER_DROPPED" and r["_upi"] and r["_flow"] not in ("INTENT", "QR") and is_collect_expiry(r["_txmsg"], r["_pgerrorcode"]):
            lab = UPI_CODES["U69"]  # some PGs (Axis, Kotak) report an expired collect as a user drop
        elif r["_st"] == "USER_DROPPED":
            lab = (UD_LABEL, UD_TEXT, "Customer / checkout", UD_SUGGEST)
        elif r["_st"] != "FAILED" and not r["_txmsg"] and not r["_error_reason"]:
            lab = ("Pending / incomplete", "No final response was received for these attempts", "Not known yet",
                   "These may still move to success or failure.")
        else:
            lab = explain(r["_upi"], r["_txmsg"], r["_pgerrorcode"], r["_error_reason"], r["_error_source"],
                          r["_cferrordescription"])
        out.append({**r, "fail_label": lab[0], "fail_meaning": lab[1], "fail_side": lab[2], "fail_suggest": lab[3]})
    lab_df = (pl.DataFrame(out, schema={**{k: sigs.schema[k] for k in keys}, "fail_label": pl.Utf8,
                                        "fail_meaning": pl.Utf8, "fail_side": pl.Utf8, "fail_suggest": pl.Utf8})
              if out else pl.DataFrame(schema={**{k: sigs.schema[k] for k in keys}, "fail_label": pl.Utf8,
                                               "fail_meaning": pl.Utf8, "fail_side": pl.Utf8, "fail_suggest": pl.Utf8}))
    return d.join(lab_df, on=keys, how="left", nulls_equal=True).drop(keys)


def stats(df: pl.DataFrame, keys: list[str]) -> pl.DataFrame:
    aggs = [pl.col("w").sum().alias("n"), pl.col("is_success").sum().alias("s"),
            pl.col("is_userdrop").sum().alias("ud"), pl.col("is_failed").sum().alias("f"),
            pl.col("is_incomplete").sum().alias("p"), pl.col("success_amount").sum().alias("gmv")]
    g = df.select(aggs) if not keys else df.group_by(keys).agg(aggs)
    return g.with_columns([
        pl.when(pl.col("n") > 0).then(pl.col("s") / pl.col("n")).alias("sr"),
        pl.when(pl.col("n") - pl.col("ud") > 0).then(pl.col("s") / (pl.col("n") - pl.col("ud"))).alias("sr_nd"),
    ])


def _top_fail(df: pl.DataFrame, key: str) -> dict:
    """segment -> (top failure label, its share of the segment's attempts), user drops excluded."""
    f = df.filter(pl.col("fail_label").is_not_null() & (pl.col("fail_label") != UD_LABEL))
    if f.is_empty():
        return {}
    tot = df.group_by(key).agg(pl.col("w").sum().alias("tot"))
    g = (f.group_by([key, "fail_label"]).agg(pl.col("w").sum().alias("k")).sort("k", descending=True)
         .group_by(key, maintain_order=True).first().join(tot, on=key))
    return {r[key]: (r["fail_label"], r["k"] / r["tot"] if r["tot"] else 0) for r in g.iter_rows(named=True)}


def _none(x):
    return "Too few peers" if x is None else x


def _pp(a, b):
    return None if a is None or b is None else (a - b) * 100


# ------------------------------------------------------------------------------------------------ sheet writer
HDR_FILL = PatternFill("solid", fgColor="1F4E78")
SEC_FILL = PatternFill("solid", fgColor="DDEBF7")
TOT_FILL = PatternFill("solid", fgColor="F2F2F2")
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
FMT = {"int": "#,##0", "pct": "0.0%", "pp": '+0.0" pp";-0.0" pp";0.0" pp"', "money": "#,##0", "text": "@"}


PARA_COLS = 7


class Sheet:
    def __init__(self, wb: Workbook, title: str):
        self.ws = wb.create_sheet(title[:31])
        self.r = 1
        self.widths: dict[int, int] = {}
        self.paras: list[tuple[int, int]] = []

    def title(self, text: str):
        c = self.ws.cell(self.r, 1, text)
        c.font = Font(bold=True, size=14, color="1F4E78")
        self.r += 1

    def line(self, text: str, bold=False, italic=False):
        c = self.ws.cell(self.r, 1, text)
        c.font = Font(bold=bold, italic=italic, color="404040" if italic else None)
        self.r += 1

    def para(self, text: str, bold=False):
        """Wrapped text across the first 8 columns (height is set in finish, when the widths are known)."""
        c = self.ws.cell(self.r, 1, text)
        c.font = Font(bold=bold)
        c.alignment = Alignment(wrap_text=True, vertical="top")
        self.ws.merge_cells(start_row=self.r, start_column=1, end_row=self.r, end_column=PARA_COLS)
        self.paras.append((self.r, len(text)))
        self.r += 1

    def section(self, text: str):
        self.r += 1
        c = self.ws.cell(self.r, 1, text.upper())
        c.font = Font(bold=True, size=12)
        c.fill = SEC_FILL
        self.r += 1

    def table(self, headers: list[str], rows: list[list], fmts: list[str], total_first=False):
        for j, h in enumerate(headers, 1):
            c = self.ws.cell(self.r, j, h)
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = HDR_FILL
            c.alignment = Alignment(wrap_text=True, vertical="center")
            c.border = BORDER
            self._w(j, min(len(h), 22))
        self.r += 1
        for i, row in enumerate(rows):
            for j, (v, f) in enumerate(zip(row, fmts), 1):
                if v is None:
                    v = "No attempts" if f == "pct" else ("" if f in ("text", "pp") else 0)
                c = self.ws.cell(self.r, j, v)
                c.border = BORDER
                if f != "text" and not isinstance(v, str):
                    c.number_format = FMT[f]
                c.alignment = Alignment(wrap_text=f == "text", vertical="top")
                if total_first and i == 0:
                    c.font = Font(bold=True)
                    c.fill = TOT_FILL
                self._w(j, len(str(v)) if f == "text" else 12)
            self.r += 1

    def _w(self, j, n):
        self.widths[j] = max(self.widths.get(j, 10), min(max(n, 10), 60))

    def finish(self):
        for j, w in self.widths.items():
            self.ws.column_dimensions[get_column_letter(j)].width = w + 2
        chars = sum(self.widths.get(j, 8) + 2 for j in range(1, PARA_COLS + 1))
        for r, n in self.paras:
            self.ws.row_dimensions[r].height = 15.5 * (n // max(int(chars * 0.95), 40) + 1)
        self.ws.sheet_view.showGridLines = False
        self.ws.freeze_panes = "A2"


SEG_HDR = ["Attempts", "Share of attempts", "SR", "SR excl. user drops", "User drop %", "Top failure reason",
           "What the data shows"]
SEG_FMT = ["int", "pct", "pct", "pct", "pct", "text", "text"]


def _real_pg():
    return pl.col("pg").is_not_null() & ~pl.col("pg").cast(pl.Utf8).str.to_uppercase().is_in(["N/A", "NA", ""])


def _special(v) -> bool:
    return v is None or str(v).startswith("Bank not ") or v == BIN_UNKNOWN


def _seg_rows(ctx: Ctx, sub: pl.DataFrame, key: str, kind: str, label_fn=None, top_n=TOP_ROWS,
              notes: bool = True, cols: str | None = None) -> list[list]:
    """cols: 'full' (top failure + note), 'top' (top failure only), 'none' (numbers only)."""
    cols = cols or ("full" if notes else "none")
    st = stats(sub, [key])
    spec = st.filter(pl.col(key).is_null() | _is_spec(pl.col(key))).sort("n", descending=True)
    st = st.filter(pl.col(key).is_not_null() & ~_is_spec(pl.col(key))).sort("n", descending=True)
    tot = int(sub.get_column("w").sum()) or 1
    tf = _top_fail(sub, key)
    rows, other = [], None
    for i, r in enumerate(st.iter_rows(named=True)):
        if i >= top_n:
            other = st.slice(i)
            break
        seg = r[key]
        name = label_fn(seg) if label_fn else seg
        top = tf.get(r[key])
        rows.append([name, r["n"], r["n"] / tot, r["sr"], r["sr_nd"], r["ud"] / r["n"] if r["n"] else None,
                     f"{top[0]} ({top[1]:.1%})" if top else "-",
                     ctx.seg_note(key, seg) if cols == "full" and key in ctx.seg else ""])
    if other is not None and other.height:
        n, s, ud = int(other["n"].sum()), int(other["s"].sum()), int(other["ud"].sum())
        segs = other.get_column(key).to_list()
        if kind == "issuer" and "cardcountry" in sub.columns:   # many (often foreign) issuers: count by country
            cc = (sub.filter(pl.col(key).is_in(segs)).group_by(key, "cardcountry").agg(pl.col("w").sum().alias("k"))
                  .sort("k", descending=True).group_by(key, maintain_order=True).first()
                  .group_by("cardcountry").agg(pl.len().alias("c")).sort("c", descending=True))
            label = f"Other issuers: {other.height} (" + ", ".join(
                f"{r['cardcountry'] or 'country unknown'} {r['c']}" for r in cc.iter_rows(named=True)) + ")"
            note = "Smaller issuers combined, counted by card country."
        else:
            label = f"Others ({other.height})"
            note = "Includes: " + ", ".join(str(label_fn(x) if label_fn else x) for x in segs) + "."
        rows.append([label, n, n / tot, s / n if n else None, s / (n - ud) if n - ud else None,
                     ud / n if n else None, "-", note])
    for r in spec.iter_rows(named=True):   # no bank / bank not sent by the PG: always last, with an explanation
        n = r["n"]
        if r[key] is None:
            name = NO_BANK if kind in ("bank", "issuer") else "Country not known" if kind == "geo" else "Not available"
            note = (f"{r['ud']:,} of these {n:,} are user drops, where no bank was recorded."
                    if kind in ("bank", "issuer") and r["ud"] else
                    "The card's BIN (first digits) is not in our BIN list, so its country and issuing bank could not "
                    "be looked up." if kind == "geo" else "Value not recorded for these attempts.")
        elif r[key] == BIN_UNKNOWN:
            name = BIN_UNKNOWN
            note = ("The card's BIN (first digits) is not in our BIN list, so its issuing bank could not be looked up.")
        else:
            name = str(r[key])
            note = ("This PG does not send the customer's bank to us, so these payments cannot be split by bank.")
        top = tf.get(r[key])
        rows.append([name, n, n / tot, r["sr"], r["sr_nd"], r["ud"] / n if n else None,
                     f"{top[0]} ({top[1]:.1%})" if top and r[key] is not None else "-", note])
    if cols == "top":
        rows = [r[:7] for r in rows]
    elif cols == "none":
        rows = [r[:6] for r in rows]
    return rows


def _seg_table(sh: Sheet, ctx: Ctx, title: str, first_col: str, sub: pl.DataFrame, key: str, kind: str,
               notes: bool = True, cols: str | None = None, **kw):
    if key not in sub.columns or sub.get_column(key).drop_nulls().is_empty():
        return False
    sh.section(title)
    cols = cols or ("full" if notes else "none")
    k = {"full": 7, "top": 6, "none": 5}[cols]
    sh.table([first_col] + SEG_HDR[:k], _seg_rows(ctx, sub, key, kind, cols=cols, **kw), ["text"] + SEG_FMT[:k])
    return True


# ------------------------------------------------------------------------------------------------ mode sheet
def _mode_sheet(wb, mode: str, d: pl.DataFrame, ctx: Ctx, hide_pg: bool, period: str, who: str) -> dict:
    sh = Sheet(wb, mode)
    mcc_sr, story = ctx.psr, ctx.story()
    tot = stats(d, []).row(0, named=True)
    sr, sr_nd = tot["sr"], tot["sr_nd"]
    sh.title(f"{who} - {mode} performance, {period}")

    fl = (d.filter(pl.col("fail_label").is_not_null()).group_by("fail_label").agg(pl.col("w").sum().alias("k"))
          .sort("k", descending=True).head(3))
    sh.section("What this data says")
    for t in story:
        sh.para("• " + t)

    # ---- 1 top-level view
    sh.section("1. Top-level view")
    hdr = ["Attempts", "Success", "User drops", "Failed", "Pending / other", "SR", "SR excl. user drops",
           "MCC avg SR", "Gap vs MCC avg", "MCC middle merchant SR", "Success value (Rs)"]
    sh.table(hdr, [[tot["n"], tot["s"], tot["ud"], tot["f"], tot["n"] - tot["s"] - tot["ud"] - tot["f"], sr, sr_nd,
                    mcc_sr, _pp(sr, mcc_sr), _none(ctx.mid_sr), tot["gmv"]]],
             ["int", "int", "int", "int", "int", "pct", "pct", "pct", "pp", "pct", "money"])

    _lost_table(sh, d, ctx)

    # ---- 2 flow / type split
    if mode == "UPI":
        _upi_flow(sh, d, ctx)
        _upi_apps(sh, d, ctx)
    elif "Card" in mode:
        _seg_table(sh, ctx, "2. Card network (scheme)", "Network", d, "cardtype", "network", cols="top")
        _read(sh, ctx.reading("cardtype"))
        _seg_table(sh, ctx, "2b. Domestic vs international cards", "Card origin", d, "card_category", "geo")
    else:
        sh.section("2. Flow / type split")
        sh.line("Not applicable for net banking: the bank view in section 4 is the main split.", italic=True)

    # ---- 4 PG
    if not hide_pg and "pg" in d.columns:
        dp = d.filter(_real_pg()) if "Card" in mode else d   # cards: leave out attempts with no PG (N/A)
        _seg_table(sh, ctx, "3. PG-wise SR", "Payment gateway (PG)", dp, "pg", "pg", notes=False)
        _read(sh, ctx.pg_reading())

    # ---- 5 bank
    if mode == "UPI":
        _remitter_banks(sh, d, ctx)
    elif "Card" in mode:
        _seg_table(sh, ctx, "4. Issuing bank SR", "Issuing bank", d, "bank_seg", "issuer", cols="top")
        _read(sh, ctx.reading("bank_seg"))
    else:
        _seg_table(sh, ctx, "4. Bank SR", "Bank", d, "bank_seg", "bank")

    # ---- 6 amount
    order = {"0-1k": 0, "1k-10k": 1, "10k-50k": 2, "50k-1L": 3, "1L-2L": 4, ">2L": 5}
    if "amount_category" in d.columns:
        sh.section("5. Amount band SR")
        rows = _seg_rows(ctx, d, "amount_category", "amount", top_n=10, notes=False)
        rows.sort(key=lambda x: order.get(str(x[0]), 9))
        sh.table(["Amount (Rs)"] + SEG_HDR[:5], rows, ["text"] + SEG_FMT[:5])
        _read(sh, ctx.reading("amount_category"))

    # ---- 7 failures
    _failure_table(sh, d, tot["n"], tot["s"], ctx, card=("Card" in mode))
    # ---- 7 trend (at the end)
    sh.section("7. Daily trend")
    day = stats(d, ["Day"]).sort("Day")
    rows = []
    for r in day.iter_rows(named=True):
        note = ctx.day_note(r["Day"])
        rows.append([r["Day"].strftime("%d %b %Y (%a)"), r["n"], r["sr"], r["sr_nd"],
                     r["ud"] / r["n"] if r["n"] else None, r["f"] / r["n"] if r["n"] else None, note])
    sh.table(["Date", "Attempts", "SR", "SR excl. user drops", "User drop %", "Failed %", "Note"], rows,
             ["text", "int", "pct", "pct", "pct", "pct", "text"])
    if d.get_column("Day").n_unique() >= 14:
        wk = stats(d, ["week_start", "Week"]).sort("week_start")
        sh.section("7b. Weekly trend (Mon-Sun)")
        sh.table(["Week", "Attempts", "SR", "SR excl. user drops", "User drop %", "Failed %"],
                 [[str(r["Week"]), r["n"], r["sr"], r["sr_nd"], r["ud"] / r["n"], r["f"] / r["n"]]
                  for r in wk.iter_rows(named=True)], ["text", "int", "pct", "pct", "pct", "pct"])

    sh.line("")
    sh.line("SR = successful payments / all attempts. SR excl. user drops removes attempts the customer abandoned. "
            "Failure reasons come from the PG error code and bank message.", italic=True)
    if mode == "UPI":
        sh.line("Intent = customer pays by tapping the app button; QR = customer scans a QR code; collect = a request is "
                "sent to the customer's UPI app to approve. The flow comes from the bankname field "
                "(link = intent, qrcode = QR, blank = collect).", italic=True)
    sh.finish()
    return {"mode": mode, "n": tot["n"], "s": tot["s"], "ud": tot["ud"], "f": tot["f"], "sr": sr, "sr_nd": sr_nd,
            "mcc_sr": mcc_sr, "mid_sr": ctx.mid_sr, "story": story, "top": fl.row(0, named=True)["fail_label"] if fl.height else None}


def _read(sh: Sheet, lines: list[str]):
    for t in lines:
        sh.para("→ " + t)


def _lost_table(sh: Sheet, d: pl.DataFrame, ctx: Ctx):
    """Every unsuccessful attempt by who it sits with, so the rows add up to 100% minus SR."""
    f = d.filter(pl.col("fail_label").is_not_null())
    if not f.height:
        return
    sh.section("1b. Where the unsuccessful attempts sit")
    side = pl.when(pl.col("fail_label") == UD_LABEL).then(pl.lit("User drops (left incomplete)")).otherwise(pl.col("fail_side"))
    g = f.group_by(side.alias("side"), "fail_label").agg(pl.col("w").sum().alias("k")).sort("k", descending=True)
    rows = []
    for sd in g.group_by("side").agg(pl.col("k").sum()).sort("k", descending=True).iter_rows(named=True):
        labs = g.filter(pl.col("side") == sd["side"])
        txt = ", ".join(f"{r['fail_label']} ({r['k']:,})" for r in labs.head(4).iter_rows(named=True))
        if labs.height > 4:
            txt += f" and {labs.height - 4} smaller reasons, all in section 6 ({int(labs['k'][4:].sum()):,})"
        rows.append([sd["side"], sd["k"], sd["k"] / ctx.n, txt])
    tot = sum(r[1] for r in rows)
    rows.append(["All unsuccessful", tot, tot / ctx.n, ""])
    sh.table(["Where it is lost", "Attempts", "% of all attempts", "Reasons"], rows, ["text", "int", "pct", "text"])
    exp = ctx.ud - ctx.fail.get(UD_LABEL, 0)
    if exp:
        _read(sh, [f"{ctx.ud:,} attempts have the status user drop. {exp:,} of them are collect requests that expired (some PGs "
                   "record these as a drop), so they are counted under Customer here."])


def _remitter_banks(sh: Sheet, d: pl.DataFrame, ctx: Ctx):
    if not _seg_table(sh, ctx, "4. Remitter bank SR (customer's bank)", "Remitter bank", d, "bank_seg", "bank"):
        return
    reached = d.filter(pl.col("txstatus").cast(pl.Utf8).is_in(["SUCCESS", "FAILED"]))
    tot = int(reached.get_column("w").sum()) or 1
    miss = (reached.filter(pl.col("bank_seg").cast(pl.Utf8).str.starts_with(NOT_SENT)).group_by("pg")
            .agg(pl.col("w").sum().alias("k")).sort("k", descending=True))
    known = tot - int(miss.get_column("k").sum()) if miss.height else tot
    msg = (f"The customer's bank is known for {known / tot:.1%} of payments that succeeded or failed. User drops have no bank recorded, "
           "so SR by bank is higher than the overall UPI SR.")
    if miss.height and not ctx.hide_pg:
        msg += (" It is missing only because these PGs do not send it to us: " +
                ", ".join(f"{r['pg']} ({r['k']:,} payments)" for r in miss.iter_rows(named=True)) + ".")
    sh.line(msg, italic=True)


def _upi_flow(sh: Sheet, d: pl.DataFrame, ctx: Ctx):
    if "flow_seg" not in d.columns:
        return
    sh.section("2. UPI flow overall (intent, QR, collect)")
    st = stats(d, ["flow_seg"]).sort("n", descending=True)
    tot = int(d.get_column("w").sum()) or 1
    exp = (d.filter(pl.col("fail_label") == "Collect request expired").group_by("flow_seg")
           .agg(pl.col("w").sum().alias("e")))
    exp = {r["flow_seg"]: r["e"] for r in exp.iter_rows(named=True)}
    rows = []
    for r in st.iter_rows(named=True):
        f = r["flow_seg"] or "Not available"
        note = ctx.seg_note("flow_seg", r["flow_seg"])
        rows.append([FLOW_NAMES.get(f, f.title()), r["n"], r["n"] / tot, r["sr"], r["sr_nd"], r["ud"] / r["n"] if r["n"] else None,
                     exp.get(r["flow_seg"], 0) / r["n"] if r["n"] else None, note])
    sh.table(["UPI flow", "Attempts", "Share of attempts", "SR", "SR excl. user drops", "User drop %",
              "Collect expired %", "What the data shows"], rows,
             ["text", "int", "pct", "pct", "pct", "pct", "pct", "text"])


def _upi_apps(sh: Sheet, a: pl.DataFrame, ctx: Ctx):
    if "app" not in ctx.seg:
        return
    sh.section("2b. Which UPI app do customers use, and how do they pay?")
    tot = int(a.get_column("w").sum()) or 1
    by = stats(a, ["app"]).sort("n", descending=True)
    fl = stats(a, ["app", "flow_seg"]) if "flow_seg" in a.columns else None
    exp = {r["app"]: r["e"] for r in a.filter(pl.col("fail_label") == "Collect request expired")
           .group_by("app").agg(pl.col("w").sum().alias("e")).iter_rows(named=True)}

    def flow(app, f):
        if fl is None:
            return 0, None
        x = fl.filter((pl.col("app") == app) & (pl.col("flow_seg") == f))
        return (int(x["n"][0]), x["sr"][0]) if x.height else (0, None)

    has_qr = fl is not None and fl.filter(pl.col("flow_seg") == "QR").height > 0

    def row(name, app_keys, note=None):
        sub = by.filter(pl.col("app").is_in(app_keys))
        n, s = int(sub["n"].sum()), int(sub["s"].sum())
        nq = sum(flow(k, "QR")[0] for k in app_keys)
        sq = sum(flow(k, "QR")[0] * (flow(k, "QR")[1] or 0) for k in app_keys)
        ni = sum(flow(k, "INTENT")[0] for k in app_keys)
        nc = sum(flow(k, "COLLECT")[0] for k in app_keys)
        si = sum(flow(k, "INTENT")[0] * (flow(k, "INTENT")[1] or 0) for k in app_keys)
        sc = sum(flow(k, "COLLECT")[0] * (flow(k, "COLLECT")[1] or 0) for k in app_keys)
        e = sum(exp.get(k, 0) for k in app_keys)
        sr_i, sr_c = (si / ni if ni else None), (sc / nc if nc else None)
        ish = ni / n if n else None
        out = [name, n, n / tot, s / n if n else None, ish, nc / n if n else None, sr_i, sr_c,
               e / n if n else None, note if note is not None else ctx.app_note(app_keys[0])]
        if has_qr:
            out.insert(6, nq / n if n else None)          # QR share after collect share
            out.insert(9, sq / nq if nq else None)        # SR on QR after SR on collect
        return out

    apps = by.get_column("app").to_list()
    big = [x for x in apps if by.filter(pl.col("app") == x)["n"][0] / tot >= 0.01][:10]
    small = [x for x in apps if x not in big]
    rows = [row("All UPI", apps, "")]
    rows += [row(x, [x]) for x in big]
    if small:
        rows.append(row(f"Other small apps ({len(small)})", small, "Includes: " + ", ".join(small) + "."))
    hdr = ["UPI app", "Attempts", "Share of all attempts", "SR", "Intent share", "Collect share", "SR on intent",
           "SR on collect", "Collect expired (% of app attempts)", "What the data shows"]
    fm = ["text", "int", "pct", "pct", "pct", "pct", "pct", "pct", "pct", "text"]
    if has_qr:
        hdr = hdr[:6] + ["QR share"] + hdr[6:8] + ["SR on QR"] + hdr[8:]
        fm = fm[:6] + ["pct"] + fm[6:8] + ["pct"] + fm[8:]
    sh.table(hdr, rows, fm, total_first=True)
    sh.line("The app name is recorded only when the app sends a response, so user drops on intent and QR have no app and SR by "
            "app is higher than the overall UPI SR.", italic=True)
    sh.line("Intent = customer pays by tapping the app button and the app opens directly. "
            + ("QR = customer scans a QR code. " if has_qr else "")
            + "Collect = a payment request is sent to the customer's UPI app and they must approve it.", italic=True)


def _failure_table(sh: Sheet, d: pl.DataFrame, n_all: int, n_succ: int, ctx: Ctx, card: bool = False):
    sh.section("6. Payment failure analysis" + (" (grouped by reason)" if card else ""))
    f = d.filter(pl.col("fail_label").is_not_null())
    rows = [["Success", "-", "Payment completed", n_succ, n_succ / n_all if n_all else None, "-", "-", "-"]]
    if f.height:
        g = (f.group_by(["fail_label", "fail_meaning", "fail_side", "fail_suggest"])
             .agg(pl.col("w").sum().alias("k")).sort("k", descending=True))
        tx, pc = _col(f, "txmsg").fill_null("(blank)"), _col(f, "pgerrorcode")
        m_expr = (pl.when((pl.col("rmode") != "UPI") & pc.is_not_null() & ~tx.str.contains(pc, literal=True))
                  .then(pc + " :: " + tx).otherwise(tx))
        msgs = (f.with_columns(m_expr.alias("_m")).group_by(["fail_label", "_m"])
                .agg(pl.col("w").sum().alias("k")).sort("k", descending=True))
        top_msg = {}
        for r in msgs.iter_rows(named=True):
            top_msg.setdefault(r["fail_label"], []).append((r["_m"], r["k"]))

        def msg_cell(lst):
            if card and len(lst) > 3:   # many PGs word the same decline differently: details on their own sheet
                return (f"{len(lst)} different bank / PG messages; each one is listed with its PG and attempts "
                        "in the 'Cards detailed failures' sheet")
            if len(lst) == 1:
                return lst[0][0]
            return "\n".join(f"{m} ({k:,})" for m, k in lst)
        later = []
        seen, shown = set(), 0
        for r in g.iter_rows(named=True):
            if r["fail_label"] in seen:     # same label reached through two mappings: merge counts
                for row in rows:
                    if row[0] == r["fail_label"]:
                        row[3] += r["k"]
                        row[4] = row[3] / n_all
                continue
            if shown >= TOP_ROWS:
                later.append((r["fail_label"], r["k"]))
                continue
            seen.add(r["fail_label"])
            shown += 1
            msg = msg_cell(top_msg.get(r["fail_label"], [("-", 0)]))
            rows.append([r["fail_label"], msg, r["fail_meaning"], r["k"], r["k"] / n_all, r["fail_side"],
                         ctx.fail_note(r["fail_label"]),
                         ctx.fail_suggest(r["fail_label"], r["fail_side"], r["fail_suggest"])])
        rest = n_all - sum(x[3] for x in rows)
        if rest > 0:
            parts = {}
            for lab, k in later:
                parts[lab] = parts.get(lab, 0) + k
            rows.append(["Other reasons", "\n".join(f"{lab} ({k:,})" for lab, k in
                                                   sorted(parts.items(), key=lambda x: -x[1])) or "-",
                         "Smaller failure reasons combined (listed with their attempts)", rest, rest / n_all, "Mixed",
                         f"None of these is above {max(max(parts.values()) / n_all, 0.001):.1%} of attempts." if parts else "", "-"])
    sh.table(["Reason", "Error code / bank message (TXMSG)", "What it means", "Attempts", "% of all attempts",
              "Whose side", "What the data shows", "Suggestion"], rows,
             ["text", "text", "text", "int", "pct", "text", "text", "text"],
             total_first=False)
    _read(sh, [t for t in [ctx.generic_line()] if t])


# ------------------------------------------------------------------------------------------------ cards detail sheet
def _cards_detail_sheet(wb, d: pl.DataFrame, hide_pg: bool, period: str):
    """Every card failure message with its PG, grouped under the same reasons as the mode sheets,
    plus the top failures of every segment that has 0% SR."""
    cards = d.filter(pl.col("rmode").str.contains("Card"))
    if cards.is_empty():
        return
    sh = Sheet(wb, "Cards detailed failures")
    sh.title(f"Cards detailed failures (credit, debit, prepaid), {period}")
    sh.line("Different PGs describe the same decline in different words. Each message below is grouped under one "
            "reason, the same reasons used in the mode sheets.", italic=True)
    f = cards.filter(pl.col("fail_label").is_not_null()).with_columns(
        _col(cards, "txmsg").fill_null("(blank)").alias("_m"), _col(cards, "pgerrorcode").fill_null("-").alias("_c"))
    n_mode = {r["rmode"]: r["n"] for r in stats(cards, ["rmode"]).iter_rows(named=True)}
    keys = ["rmode", "fail_label", "_c", "_m"] if hide_pg else ["rmode", "fail_label", "pg", "_c", "_m"]
    g = f.group_by(keys).agg(pl.col("w").sum().alias("k"))
    lab_tot = f.group_by(["rmode", "fail_label"]).agg(pl.col("w").sum().alias("lt"))
    g = g.join(lab_tot, on=["rmode", "fail_label"]).sort(["rmode", "lt", "fail_label", "k"],
                                                          descending=[False, True, False, True])
    for mode in [m for m in MODES if m in n_mode]:
        sub = g.filter(pl.col("rmode") == mode)
        if sub.is_empty():
            continue
        sh.section(f"{mode}: failures by reason, PG and message")
        hdr = ["Reason", "Reason total", "% of all attempts"] + ([] if hide_pg else ["PG"]) + [
            "PG error code", "Bank / PG message (TXMSG)", "Attempts", "% of all attempts"]
        fm = ["text", "int", "pct"] + ([] if hide_pg else ["text"]) + ["text", "text", "int", "pct"]
        rows, last = [], None
        for r in sub.iter_rows(named=True):
            first = r["fail_label"] != last
            last = r["fail_label"]
            rows.append([r["fail_label"] if first else "", r["lt"] if first else "",
                         r["lt"] / n_mode[mode] if first else ""] + ([] if hide_pg else [
                            r["pg"] if r["pg"] and str(r["pg"]).upper() not in ("N/A", "NA") else "-"]) +
                        [r["_c"], r["_m"], r["k"], r["k"] / n_mode[mode]])
        sh.table(hdr, rows, fm)

    # segments with 0% SR: what failed there
    sh.section("Segments with 0% SR and what failed there")
    dims = [("cardtype", "Network"), ("bank_seg", "Issuing bank"), ("card_category", "Card origin"),
            ("amount_category", "Amount band")] + ([] if hide_pg else [("pg", "PG")])
    rows = []
    for key, nm in dims:
        if key not in cards.columns:
            continue
        src = cards.filter(_real_pg()) if key == "pg" else cards
        st = stats(src, ["rmode", key]).filter((pl.col("s") == 0) & pl.col(key).is_not_null())
        for r in st.sort("n", descending=True).iter_rows(named=True):
            sub = f.filter((pl.col("rmode") == r["rmode"]) & (pl.col(key) == r[key]))
            top = (sub.group_by("fail_label").agg(pl.col("w").sum().alias("k")).sort("k", descending=True).head(3))
            msgs = (sub.group_by("_m").agg(pl.col("w").sum().alias("k")).sort("k", descending=True).head(3))
            rows.append([r["rmode"], nm, str(r[key]), r["n"],
                         "\n".join(f"{t['fail_label']} ({t['k']:,})" for t in top.iter_rows(named=True)) or "-",
                         "\n".join(f"{m['_m']} ({m['k']:,})" for m in msgs.iter_rows(named=True)) or "-"])
    if rows:
        sh.table(["Mode", "Split", "Segment", "Attempts (0 successful)", "Top failure reasons",
                  "Top bank / PG messages"], rows, ["text", "text", "text", "int", "text", "text"])
    else:
        sh.line("No card segment has 0% SR in this period.", italic=True)
    sh.finish()


# ------------------------------------------------------------------------------------------------ MCC sheet
def _mcc_sheet(wb, d: pl.DataFrame, peers: pl.DataFrame | None, mcc: str, hide_pg: bool, period: str, ctxs: dict):
    sh = Sheet(wb, "MCC Avg SR")
    sh.title(f"MCC average SR comparison (MCC {mcc or 'unknown'}), {period}")
    if peers is None or peers.is_empty():
        sh.line("No MCC peer rows in this upload. Download question 23625 again (the current version adds the MCC "
                "benchmark automatically) and upload that file.", italic=True)
        sh.finish()
        return {}
    sh.line("MCC peers = all other merchants with the same MCC, same dates and modes (the merchant itself is "
            "excluded). Gap = merchant SR minus MCC SR, in percentage points (pp).", italic=True)
    hdr_cmp = ["Merchant attempts", "Merchant SR", "Merchant SR excl. user drops", "MCC peer attempts",
               "MCC avg SR", "MCC SR excl. user drops", "Gap vs MCC", "What the data shows"]
    fm = ["int", "pct", "pct", "int", "pct", "pct", "pp", "text"]

    def _intl(x, r):
        k = "pg" if "pg" in r else "cardtype"
        x = x.filter((pl.col("rmode") == r["rmode"]) & (pl.col(k).cast(pl.Utf8) == str(r[k])))
        return int(x.filter(pl.col("card_category") == "INTERNATIONAL")["w"].sum()) / max(int(x["w"].sum()), 1)

    def cmp_rows(keys, label_fn, kind):
        m, p = stats(d, keys), stats(peers, keys).rename({c: f"p_{c}" for c in ["n", "s", "ud", "f", "p", "gmv",
                                                                                 "sr", "sr_nd"]})
        j = m.join(p, on=keys, how="left", nulls_equal=True).sort("n", descending=True)
        rows = []
        for r in j.iter_rows(named=True):
            gap = _pp(r["sr"], r["p_sr"])
            tot_n = ctxs[r["rmode"]].n if r.get("rmode") in ctxs else sum(c.n for m_, c in ctxs.items() if m_ == "UPI")
            if r["p_n"] is None or r["p_n"] < 200:
                note = "Too few peer payments to compare."
            elif r["n"] < MIN_N:
                note = f"Only {r['n']:,} merchant attempts, too few to compare."
            elif not differs(r["s"], r["n"], r["p_s"], r["p_n"]):
                note = "No real difference from peers."
            elif kind == "mode" and r["rmode"] in ctxs:
                note = " ".join(ctxs[r["rmode"]].gap_story()[1:]) or f"{pp(gap / 100)} {'below' if gap < 0 else 'above'} peers."
            else:
                nd = _pp(r["sr_nd"], r["p_sr_nd"])
                eff = r["n"] / tot_n * abs(gap) / 100 if tot_n else 0
                note = f"{pp(gap / 100)} {'below' if gap < 0 else 'above'} peers."
                fa, fb = (_intl(x, r) for x in (d, peers)) if kind in ("pg", "network") and "Card" in r["rmode"] else (0, 0)
                if abs(fa - fb) >= 0.15:     # different card origin, so the two SRs are not like for like
                    note += f" Card origin differs: {fa:.0%} of attempts here are international cards, {fb:.0%} at peers."
                elif gap < 0 and nd is not None and nd > -2:
                    note += (f" Without user drops it is {p1(r['sr_nd'])} against {p1(r['p_sr_nd'])}, so the gap is customers "
                             f"leaving ({p1(r['ud'] / r['n'])} here, {p1(r['p_ud'] / r['p_n'])} at peers).")
                elif gap < 0 and eff >= 0.005:
                    note += f" Matching peers here would add about {pp(eff)} to the overall {r.get('rmode', 'UPI')} SR."
            rows.append([label_fn(r)] + [r["n"], r["sr"], r["sr_nd"], r["p_n"], r["p_sr"], r["p_sr_nd"], gap, note])
        return rows

    sh.section("1. By mode")
    rows = cmp_rows(["rmode"], lambda r: r["rmode"], "mode")
    sh.table(["Mode"] + hdr_cmp, rows, ["text"] + fm)
    res = {r[0]: r[5] for r in rows}
    if not hide_pg:
        sh.section("2. By mode and PG (same PG, apples to apples)")
        sh.table(["Mode / PG"] + hdr_cmp,
                 [r for r in cmp_rows(["rmode", "pg"], lambda r: f"{r['rmode']} / {str(r['pg'] or 'N/A').upper()}", "pg")
                  if not r[0].endswith("/ N/A")], ["text"] + fm)
    if "flow_seg" in d.columns and d.filter(pl.col("rmode") == "UPI").height:
        sh.section("3. UPI flow (intent vs collect)")
        sh.table(["UPI flow"] + hdr_cmp, [r for r in cmp_rows(["flow_seg"], lambda r: FLOW_NAMES.get(str(r["flow_seg"]), str(r["flow_seg"]).title()),
                                                              "flow_seg") if r[0] != "None"], ["text"] + fm)
    cards = d.filter(pl.col("rmode").str.contains("Card"))
    if cards.height:
        sh.section("4. Cards by network")
        sh.table(["Mode / network"] + hdr_cmp,
                 [r for r in cmp_rows(["rmode", "cardtype"], lambda r: f"{r['rmode']} / {r['cardtype']}", "network")
                  if "Card" in r[0]], ["text"] + fm)
    sh.section("5. Daily SR vs MCC by mode")
    m = stats(d, ["Day", "rmode"])
    p = stats(peers, ["Day", "rmode"]).select("Day", "rmode", pl.col("sr").alias("p_sr"), pl.col("n").alias("p_n"))
    j = m.join(p, on=["Day", "rmode"], how="left").sort(["rmode", "Day"])
    sh.table(["Date", "Mode", "Merchant attempts", "Merchant SR", "MCC avg SR", "Gap vs MCC"],
             [[r["Day"].strftime("%d %b %Y"), r["rmode"], r["n"], r["sr"], r["p_sr"], _pp(r["sr"], r["p_sr"])]
              for r in j.iter_rows(named=True)], ["text", "text", "int", "pct", "pct", "pp"])
    sh.finish()
    return res


# ------------------------------------------------------------------------------------------------ entry point
def _prep(df: pl.DataFrame, hide_pg: bool = False) -> pl.DataFrame:
    d = df.with_columns(report_mode_expr().alias("rmode"))
    # one bank column per mode: UPI -> remitter bank (IFSC code -> name), cards / NB -> bankname
    rb = _col(d, "remitter_bank").replace(IFSC_BANKS) if "remitter_bank" in d.columns else pl.lit(None, pl.Utf8)
    reached = pl.col("txstatus").cast(pl.Utf8).is_in(["SUCCESS", "FAILED"])
    upi_bank = (pl.when(rb.is_not_null()).then(rb)
                .when(reached).then(pl.lit("Bank not available") if hide_pg else pl.lit(NOT_SENT) + _col(d, "pg").str.to_uppercase())
                .otherwise(None))
    d = d.with_columns(
        pl.when(pl.col("rmode") == "UPI").then(upi_bank if "remitter_bank" in d.columns else rb)
        .when(pl.col("rmode").str.contains("Card") & _col(d, "bankname").is_null() & reached)
        .then(pl.lit(BIN_UNKNOWN))
        .otherwise(_col(d, "bankname")).alias("bank_seg"),
        pl.when(pl.col("rmode") == "UPI").then(_col(d, "sub_category").str.replace("UPI_", ""))
        .otherwise(None).alias("flow_seg"),
        _col(d, "cardtype").alias("cardtype"), _col(d, "pg").alias("pg"),
        _col(d, "amount_category").alias("amount_category"),
        _col(d, "card_category").replace({"IPG": "INTERNATIONAL", "UNKNOWN": None}).alias("card_category"))
    app = _col(d, "upi_app").str.to_uppercase().replace(APP_NAMES)
    d = d.with_columns(pl.when(pl.col("rmode") == "UPI").then(
        pl.coalesce([app, _col(d, "psp_app")]).fill_null("App not recorded")).otherwise(None).alias("app"))
    return d


def build_merchant_report(df: pl.DataFrame, peers: pl.DataFrame | None = None, mcc: str = "",
                          hide_pg: bool = False, merchant_name: str = "", extra: dict | None = None) -> bytes:
    """extra: MCC peer summaries from question 23625 (dq.peer_extra: failure messages, issuer, amount band)."""
    d = add_failure_labels(_prep(df, hide_pg))
    pm = {"UPI": "UPI", "CREDIT_CARD": "Credit Card", "DEBIT_CARD": "Debit Card", "PREPAID_CARD": "Prepaid Card",
          "NET_BANKING": "Net Banking"}
    others: dict = {}
    extra = dict(extra or {})
    for m, n, x in extra.pop("mid", []):
        others.setdefault(pm.get(m), []).append((n, x))
    extra = {k: _prep(v, hide_pg) for k, v in (extra or {}).items() if v is not None and not v.is_empty()}
    if "fail" in extra:
        extra["fail"] = add_failure_labels(extra["fail"])
    p = _prep(peers) if peers is not None and not peers.is_empty() else None
    mids = sorted({str(x) for x in d.get_column("merchantid").cast(pl.Utf8).unique().to_list()})
    who = (merchant_name + " " if merchant_name else "") + f"(MID {', '.join(mids[:5])}{'…' if len(mids) > 5 else ''})"
    d0, d1 = d.get_column("Day").min(), d.get_column("Day").max()
    period = f"{d0:%d %b %Y} to {d1:%d %b %Y}"

    wb = Workbook()
    wb.remove(wb.active)
    summ = Sheet(wb, "Summary")
    present = [m for m in MODES if d.filter(pl.col("rmode") == m).height]
    by_mode = lambda x, m: None if x is None else x.filter(pl.col("rmode") == m)   # noqa: E731
    ctxs = {m: Ctx(m, by_mode(d, m), by_mode(p, m), {**{k: by_mode(v, m) for k, v in extra.items()}, "mid": others.get(m, [])}, hide_pg, mcc) for m in present}
    results = [_mode_sheet(wb, m, by_mode(d, m), ctxs[m], hide_pg, period, who) for m in present]
    _cards_detail_sheet(wb, d, hide_pg, period)
    _mcc_sheet(wb, d, p, mcc, hide_pg, period, ctxs)

    # ---- summary (written last, moved first)
    summ.title(f"{who} - SR report, {period}")
    summ.line(f"MCC: {mcc or 'not in data'}  |  Modes: {', '.join(present) or 'none'}")
    summ.section("Overview by mode")
    tot_n = sum(r["n"] for r in results) or 1
    rows = []
    for r in results:
        gap = _pp(r["sr"], r["mcc_sr"])
        rows.append([r["mode"], r["n"], r["n"] / tot_n, r["sr"], r["sr_nd"], r["s"], r["ud"], r["f"], _none(r["mcc_sr"]), gap,
                     _none(r["mid_sr"])])
    summ.table(["Mode", "Attempts", "Share of attempts", "SR", "SR excl. user drops", "Success", "User drops",
                "Failed", "MCC avg SR", "Gap vs MCC avg", "MCC middle merchant SR"], rows,
               ["text", "int", "pct", "pct", "pct", "int", "int", "int", "pct", "pp", "pct"])
    summ.section("What the data says, mode by mode")
    for r in sorted(results, key=lambda x: -x["n"]):     # largest mode first
        summ.para(f"{r['mode']} ({'under 1%' if r['n'] / tot_n < 0.01 else format(r['n'] / tot_n, '.0%')} of attempts)", bold=True)
        for t in r["story"]:
            summ.para("• " + t)
    other = d.filter(~pl.col("rmode").is_in(MODES))
    if other.height:
        o = stats(other, ["rmode"]).sort("n", descending=True)
        summ.line("")
        summ.line("Not in this report: " + ", ".join(f"{r['rmode']} ({r['n']:,} attempts, SR {r['sr']:.1%})"
                                                     for r in o.iter_rows(named=True)), italic=True)
    summ.section("How to read this report")
    for t in ["Each mode has its own sheet with the same sections: what the data says, top-level view, "
              "flow / type split, PG-wise SR, bank SR, amount bands, the payment failure analysis, and the daily and "
              "weekly trend at the end. Card failure messages by PG are in the 'Cards detailed failures' sheet.",
              "SR = successful payments / all attempts. SR excl. user drops = success / (attempts - user drops).",
              "MCC avg SR = SR of all other merchants with the same MCC on the same mode and dates (MCC Avg SR sheet). Large "
              "merchants weigh more in it. MCC middle merchant SR = half of the peers (200+ attempts) are above it, half below.",
              "Suggestions are indicative: 'may improve SR' means it should be confirmed with a trial or more data."]:
        summ.para("• " + t)
    summ.finish()
    wb.move_sheet("Summary", offset=-len(wb.sheetnames) + 1)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
