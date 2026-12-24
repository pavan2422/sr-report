"""Explanations for the merchant SR report, computed from the data.

Rule: no sentence may assume a direction or a cause. Every comparison is calculated first (segment vs the rest
of the mode, segment vs MCC peers on the same segment) and the sentence is chosen from the result, with the
numbers in it. When the data cannot support a statement, nothing is said.
"""
from __future__ import annotations

from math import sqrt

import polars as pl

MIN_N = 100
DEPRECATED_PGS = {"YESUPI", "KOTAKUPI"}   # never suggested as an alternative
UD = "Customer dropped (did not complete)"
EXPIRED = "Collect request expired"
NOT_A_SEGMENT = ("Bank not", "Issuer not known", "App not recorded", "N/A")
KEY_NAME = {"flow_seg": "UPI flow", "pg": "PG", "app": "UPI app", "bank_seg": "bank", "cardtype": "card network",
            "card_category": "card origin", "amount_category": "amount band"}
SHOW = {"INTENT": "intent", "COLLECT": "collect", "QR": "QR", "DOMESTIC": "domestic cards",
        "INTERNATIONAL": "international cards"}
MCC_NAMES = {
    "4111": "local transport", "4112": "railways", "4121": "taxis", "4131": "bus lines", "4511": "airlines",
    "4722": "travel agencies", "4814": "telecom", "4816": "online services", "4899": "cable and broadband",
    "4900": "utilities", "5045": "computers", "5311": "department stores", "5399": "general merchandise",
    "5411": "grocery", "5499": "food stores", "5541": "fuel", "5552": "EV charging", "5611": "men's clothing",
    "5621": "women's clothing", "5651": "family clothing", "5661": "shoes", "5691": "clothing", "5699": "apparel",
    "5712": "furniture", "5732": "electronics", "5812": "restaurants", "5814": "fast food", "5815": "digital media",
    "5816": "digital games", "5817": "digital apps", "5818": "digital goods", "5912": "pharmacies",
    "5941": "sporting goods", "5942": "books", "5944": "jewellery", "5945": "toys and games", "5977": "cosmetics",
    "5999": "specialty retail", "6012": "financial institutions", "6051": "wallets and quasi cash",
    "6211": "brokers and securities", "6300": "insurance", "6513": "real estate and rent", "6540": "prepaid load",
    "7011": "hotels", "7277": "counselling", "7298": "health and beauty spas", "7349": "cleaning services",
    "7372": "software", "7392": "consulting", "7399": "business services", "7832": "cinemas", "7922": "events",
    "7995": "gaming", "7996": "amusement parks", "7997": "clubs and gyms", "8011": "doctors", "8062": "hospitals",
    "8099": "health services", "8211": "schools", "8220": "colleges", "8241": "correspondence schools",
    "8299": "education services", "8398": "charities", "8661": "religious organisations", "8999": "professional services",
    "9311": "tax payments", "9399": "government services"}
PLAIN = {UD: "user drops"}
UPI_TYPE = {"UPI_PPI": "wallet (PPI) on UPI", "UPI_CREDIT_CARD": "credit card on UPI", "UPI_CREDIT_LINE": "credit line on UPI"}
GENERIC = "Debit failed at customer's bank"   # U30 without the customer's bank's own reason
REST = {"app": "the other apps", "bank_seg": "the other banks"}


def p1(x) -> str:
    return f"{x:.1%}"


def pp(x) -> str:
    return f"{abs(x) * 100:.1f} pp"


def show(seg) -> str:
    return SHOW.get(str(seg), str(seg))


def plain(label: str) -> str:
    t = PLAIN.get(label, label)
    return t if t[:2].isupper() or t.startswith("UPI") else t[0].lower() + t[1:]


def on(key, seg) -> str:
    """'on intent', 'on international cards', 'in Rs 1k-10k'"""
    return f"in Rs {seg}" if key == "amount_category" else f"on {show(seg)}"


def is_real(seg) -> bool:
    return seg is not None and str(seg) != "" and not str(seg).startswith(NOT_A_SEGMENT)


def differs(s1, n1, s2, n2, floor=0.03) -> bool:
    """True when two success rates differ by more than `floor` and by more than chance explains (95%)."""
    if not n1 or not n2:
        return False
    a, b = s1 / n1, s2 / n2
    return abs(a - b) >= max(floor, 1.96 * sqrt(a * (1 - a) / n1 + b * (1 - b) / n2))


def att(n) -> str:
    return f"{n:,} attempt{'' if n == 1 else 's'}"


def _join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


class Ctx:
    """Counts for one mode: merchant `d`, MCC peers `p` (daily), `extra` peer summaries (fail / bank / amt)."""

    def __init__(self, mode: str, d: pl.DataFrame, p=None, extra: dict | None = None, hide_pg=False, mcc=""):
        self.mode, self.d, self.hide_pg = mode, d, hide_pg
        self.mcc = f"MCC {mcc}" + (f" ({MCC_NAMES[mcc]})" if mcc in MCC_NAMES else "") if mcc and "," not in mcc else "the same MCC"
        keys = {"UPI": ["flow_seg", "app", "pg", "bank_seg", "amount_category"],
                "Net Banking": ["bank_seg", "pg", "amount_category"]}.get(
                    mode, ["cardtype", "card_category", "pg", "bank_seg", "amount_category"])
        self.keys = [k for k in keys if k in d.columns and not (k == "pg" and hide_pg)]
        self.n, self.s = int(d["w"].sum()), int(d["is_success"].sum())
        self.sr = self.s / self.n if self.n else None
        self.ud = int(d["is_userdrop"].sum())
        self.seg = {k: self._counts(d, k) for k in self.keys}
        self.fail = self._fails(d)
        self.segfail = {k: self._segfails(d, k) for k in self.keys}
        self.seg["Day"], self.segfail["Day"] = self._counts(d, "Day"), self._segfails(d, "Day")
        self.base = {}
        for k in self.keys + ["Day"]:
            real = [x for x in self.seg[k] if is_real(x)] if mode == "UPI" and k in ("app", "bank_seg") else list(self.seg[k])
            f: dict = {}
            for x in real:
                for lab, w in self.segfail[k].get(x, {}).items():
                    f[lab] = f.get(lab, 0) + w
            self.base[k] = (sum(self.seg[k][x][0] for x in real), sum(self.seg[k][x][1] for x in real),
                            sum(self.seg[k][x][2] for x in real), f)
        extra = extra or {}
        self.peer: dict[str, dict] = {}
        self.pn = self.ps = self.pud = 0
        # other merchants of the MCC, one (attempts, SR) each, no names: shows how many peers there are and the rank
        self.others = sorted((x / n for n, x in extra.get("mid", []) if n >= 200), reverse=True)
        self.mid_sr = self.others[len(self.others) // 2] if len(self.others) >= 5 else None
        if p is not None and p.height:
            self.pn, self.ps, self.pud = int(p["w"].sum()), int(p["is_success"].sum()), int(p["is_userdrop"].sum())
            for k in ("flow_seg", "pg", "cardtype", "card_category"):
                if k in self.keys:
                    self.peer[k] = self._counts(p, k)
        if mode != "UPI" and extra.get("bank") is not None and "bank_seg" in self.keys:
            self.peer["bank_seg"] = self._counts(extra["bank"], "bank_seg")
        if extra.get("amt") is not None and "amount_category" in self.keys:
            self.peer["amount_category"] = self._counts(extra["amt"], "amount_category")
        self.psr = self.ps / self.pn if self.pn >= MIN_N else None
        # peer failure reasons: UPI only (the NPCI code is in the message; card messages need the PG code)
        pf = extra.get("fail") if mode == "UPI" else None
        self.pfail = self._fails(pf) if pf is not None and pf.height and self.pn else {}
        # these rows hold successes too and may cover only the last days of the range, so rates use their own attempts
        col = pf.filter(pl.col("flow_seg") == "COLLECT") if self.pfail else None
        self.pfn = int(pf["w"].sum()) if self.pfail else 0
        self.pcol = (self._fails(col).get(EXPIRED, 0), int(col["w"].sum())) if self.pfail else (0, 0)
        first = pf["Day"].min() if self.pfail else None
        self.pwin = (f" in the last {(d['Day'].max() - first).days + 1} days" if first and first > d["Day"].min() else "")

    @staticmethod
    def _counts(df, key) -> dict:
        g = df.group_by(pl.col(key).cast(pl.Utf8)).agg(pl.col("w").sum(), pl.col("is_success").sum(),
                                                       pl.col("is_userdrop").sum())
        return {r[0]: (int(r[1]), int(r[2]), int(r[3])) for r in g.iter_rows()}

    @staticmethod
    def _fails(df) -> dict:
        g = df.filter(pl.col("fail_label").is_not_null()).group_by("fail_label").agg(pl.col("w").sum())
        return dict(sorted(((r[0], int(r[1])) for r in g.iter_rows()), key=lambda x: -x[1]))

    @staticmethod
    def _segfails(df, key) -> dict:
        g = (df.filter(pl.col("fail_label").is_not_null()).group_by(pl.col(key).cast(pl.Utf8), "fail_label")
             .agg(pl.col("w").sum()))
        out: dict = {}
        for k, lab, w in g.iter_rows():
            out.setdefault(k, {})[lab] = int(w)
        return out

    # ------------------------------------------------------------------ why one segment differs from the rest
    def drivers(self, key, seg, lower: bool, top=2, skip_ud=False) -> str:
        """The failure reasons whose rate differs most between this segment and the rest of its pool."""
        bn, bs, _, bf = self.base[key]
        n, s, _ = self.seg[key][seg]
        rest = bn - n
        here, diffs = self.segfail[key].get(seg, {}), []
        for lab, w in bf.items():
            if skip_ud and lab == UD:
                continue
            a, b = here.get(lab, 0) / n, (w - here.get(lab, 0)) / rest
            diffs.append((a - b if lower else b - a, lab, a, b))
        diffs.sort(reverse=True)
        total = 0.05 if skip_ud else abs(s / n - (bs - s) / rest)
        keep = [x for x in diffs[:top] if x[0] >= 0.01 and x[0] >= 0.2 * total] or [x for x in diffs[:3] if x[0] >= 0.02]
        where = "on other days" if key == "Day" else "elsewhere"
        return _join([f"{plain(lab)} ({p1(a)} of attempts here, {p1(b)} {where})" for _, lab, a, b in keep]) if keep else ""

    def peer_line(self, key, seg) -> str:
        c = self.peer.get(key, {}).get(seg)
        n, s, _ = self.seg[key][seg]
        if not c or c[0] < MIN_N or n < MIN_N:
            return ""
        a, b = s / n, c[1] / c[0]
        if not differs(s, n, c[1], c[0]):
            return f"MCC peers get a similar {p1(b)} on the same {KEY_NAME[key]}."
        if a < b:
            return f"MCC peers get {p1(b)} on the same {KEY_NAME[key]}, so the lower SR is specific to this merchant's payments."
        return f"MCC peers get {p1(b)} on the same {KEY_NAME[key]}, so this merchant does better than its category there."

    def seg_note(self, key, seg) -> str:
        seg = None if seg is None else str(seg)
        n, s, ud = self.seg[key][seg]
        if n < MIN_N:
            return f"Only {att(n)}, too few to read a pattern."
        bn, bs, bud, _ = self.base[key]
        rest_n, rest_s, rest = bn - n, bs - s, REST.get(key, "the rest") if self.mode == "UPI" or key == "bank_seg" else "the rest"
        sr, peer = s / n, self.peer_line(key, seg)
        exp = ud - self.segfail[key].get(seg, {}).get(UD, 0)
        if key == "flow_seg" and exp >= max(5, 0.01 * n):       # the user drop column holds expired collect requests here
            peer = (f"{'All' if exp == ud else f'{exp:,}'} of the {ud:,} user drops here are collect requests that expired, which "
                    f"some PGs record as a drop. {peer}").strip()
        if rest_n < MIN_N or n / bn >= 0.97:
            top = self._top_fails(self.segfail[key].get(seg, {}), n)
            return " ".join(x for x in [f"Carries {n / bn:.0%} of attempts, so it sets the overall SR.", top, peer] if x)
        rsr = rest_s / rest_n
        # the same comparison with user drops set aside; both are told when they point in different directions
        flip = ""
        if n - ud >= MIN_N and rest_n - (bud - ud) >= MIN_N and bud:
            a, b = s / (n - ud), rest_s / (rest_n - (bud - ud))
            if differs(s, n - ud, rest_s, rest_n - (bud - ud)) and ((a < b) != (sr < rsr) or abs(sr - rsr) < 0.03):
                why = self.drivers(key, seg, a < b, skip_ud=True)
                flip = (f" Once user drops are set aside it is {'lower' if a < b else 'higher'}: {p1(a)} here, {p1(b)} on {rest}"
                        + (f", with {'more' if a < b else 'less'} lost to {why}." if why else "."))
        if not differs(s, n, rest_s, rest_n):
            return " ".join(x for x in [f"Close to {rest} ({p1(rsr)}).{flip}", peer] if x)
        lower = sr < rsr
        out = f"{pp(sr - rsr)} {'below' if lower else 'above'} {rest} ({p1(rsr)})."
        why = self.drivers(key, seg, lower)
        if why:
            out += f" {'More' if lower else 'Less'} is lost to {why}."
        if bn == self.n and lower and n / bn <= 0.6 and rsr - self.sr >= 0.005:
            out += f" Without these attempts {self.mode} SR would be {p1(rsr)} instead of {p1(self.sr)}."
        return out + flip + (" " + peer if peer else "")

    def _top_fails(self, fails: dict, n: int, k=2) -> str:
        t = sorted(((lab, w) for lab, w in fails.items() if w / n >= 0.01), key=lambda x: -x[1])[:k]
        return ("Largest losses: " + _join([f"{plain(lab)} ({p1(w / n)})" for lab, w in t]) + ".") if t else ""

    # ------------------------------------------------------------------ one failure reason
    def concentration(self, label) -> str:
        """Where one failure reason sits, against that segment's share of attempts that were not user drops."""
        k, best, self.set_aside, self.where = self.fail[label], None, set(), None
        base = 1 if label == UD else 0          # user drops are compared on all attempts
        tot = self.n - (0 if base else self.ud)
        for key in self.keys:
            if label == EXPIRED and key == "flow_seg":
                continue
            for seg, (n, _, ud) in self.seg[key].items():
                w, m = self.segfail[key].get(seg, {}).get(label, 0), n - (0 if base else ud)
                if not is_real(seg) or m < MIN_N or w < 20:
                    continue
                fs, ns = w / k, m / tot
                if key == "pg" and ((not base and self._pg_fail_gap(seg) < 0.01) or self.foreign_pg(seg)):
                    if fs >= 0.3 and fs / ns >= 1.4:
                        self.set_aside.add(key)
                    continue
                if fs >= 0.3 and fs / ns >= 1.4 and fs - ns >= 0.12 and (best is None or fs - ns > best[0]):
                    best = (fs - ns, key, seg, fs, ns)
        if not best:
            return ""
        _, key, seg, fs, ns = best
        self.where = (key, seg, fs)
        name = f"Rs {seg}" if key == "amount_category" else show(seg)
        out = (f"{fs:.0%} of these are {on(key, seg)}, which {'have' if name.endswith('cards') else 'has'} {ns:.0%} of attempts"
               + ("" if base else " once user drops are set aside") + ".")
        nd = self.no_drop_pgs() if key == "pg" else []
        if key == "pg" and base and nd:
            out += f" {_join(nd)} {'records' if len(nd) == 1 else 'record'} no user drops at all, so this split is partly how PGs record them."
        elif seg in nd:
            out += f" {seg} records no user drops, so customers who left are likely counted in its failures."
        elif key == "pg" and not base:
            a, b = self._pg_fail(seg)
            out += f" Its overall failure rate is also higher ({p1(a)}, {p1(b)} on the other PGs{', user drops included' if nd or self.no_drop_pgs() else ''})."
        return out

    def _pg_fail(self, pg):
        """(failure rate of a PG, of the other PGs). User drops are set aside, unless a PG never records them."""
        n, s, ud = self.seg["pg"][pg]
        keep = bool(self.no_drop_pgs())
        m, rest = n - (0 if keep else ud), self.n - n - (0 if keep else self.ud - ud)
        return (1 - s / m, 1 - (self.s - s) / rest) if m and rest >= MIN_N else (0.0, 0.0)

    def _pg_fail_gap(self, pg) -> float:
        a, b = self._pg_fail(pg)
        return a - b

    def generic_line(self) -> str:
        """Some PGs return most declines as plain U30, which hides the reason the other PGs do report."""
        if self.mode != "UPI" or "pg" not in self.keys:
            return ""
        g = {}
        for pg, (n, s, ud) in self.seg["pg"].items():
            f = {l: w for l, w in self.segfail["pg"].get(pg, {}).items() if l not in (UD, EXPIRED)}
            if is_real(pg) and sum(f.values()) >= MIN_N:
                g[pg] = (f.get(GENERIC, 0) / sum(f.values()), f, sum(f.values()))
        hidden = [k for k, v in g.items() if v[0] >= 0.5]
        clear = [k for k, v in g.items() if v[0] <= 0.25]
        if not hidden or not clear:
            return ""
        b = max(clear, key=lambda k: g[k][2])
        top = sorted(((l, w) for l, w in g[b][1].items() if l != GENERIC), key=lambda x: -x[1])[:3]
        return (_join([f"{h} returns {g[h][0]:.0%} of its declines" for h in hidden]) + " as a general U30 without the customer's "
                f"bank's reason. {b} does return the reason, and there the "
                f"failures are mainly " + _join([f"{plain(l)} ({w / g[b][2]:.0%})" for l, w in top]) +
                ", which is the best guide to what sits inside the U30 count.")

    def day_spike(self, label) -> str:
        x = self.d.filter(pl.col("fail_label") == label).group_by("Day").agg(pl.col("w").sum()).sort("w", descending=True)
        days = self.d["Day"].n_unique()
        if days < 4 or not x.height:
            return ""
        day, w = x.row(0)
        n = int(self.d.filter(pl.col("Day") == day)["w"].sum())
        r, rest = w / n, (self.fail[label] - w) / max(self.n - n, 1)
        if w >= 30 and r >= 2.5 * rest and w / self.fail[label] >= 0.2:
            return f"Spiked on {day:%d %b}: {p1(r)} of that day's attempts against {p1(rest)} on other days."
        return ""

    def fail_note(self, label) -> str:
        k = self.fail[label]
        rate = k / self.n
        if k < 30 or rate < 0.001:
            return (f"Only {att(k)}, too few to read a pattern." if rate >= 0.005 else f"Too small to move SR ({att(k)}).")
        out = []
        if label == EXPIRED and "COLLECT" in self.seg.get("flow_seg", {}):
            cn = self.seg["flow_seg"]["COLLECT"][0]
            ck = self.segfail["flow_seg"].get("COLLECT", {}).get(label, 0)
            if cn >= MIN_N and ck:
                t = f"{p1(ck / cn)} of this merchant's collect requests expired"
                if self.pcol[1] >= MIN_N:
                    t += f" ({p1(self.pcol[0] / self.pcol[1])} at MCC peers{self.pwin})"
                out.append(t + ".")
        elif self.pfail:
            pr = self.pfail.get(label, 0) / self.pfn
            if differs(k, self.n, self.pfail.get(label, 0), self.pfn, floor=0.005):
                out.append(f"{'Higher' if rate > pr else 'Lower'} than MCC peers ({p1(rate)} of attempts here, {p1(pr)} there{self.pwin}).")
            else:
                out.append(f"Similar to MCC peers ({p1(rate)} here, {p1(pr)} there{self.pwin}).")
        c, day = self.concentration(label), self.day_spike(label)
        out += [x for x in (c, day) if x]
        if not c and (rate >= 0.01 or not out) and label not in (GENERIC, EXPIRED):
            dims = [KEY_NAME[x] for x in self.keys if x not in self.set_aside and not (label == UD and self.mode == "UPI" and x in ("app", "bank_seg")) and sum(1 for q in self.seg[x] if is_real(q)) > 1]
            if dims:
                out.append(f"Not concentrated on any one {' or '.join([', '.join(dims[:-1]), dims[-1]] if len(dims) > 1 else dims)}.")
        return " ".join(out)

    def fail_suggest(self, label, side, default) -> str:
        """The suggestion for a reason, worked out from where that reason sits in this merchant's data."""
        k = self.fail.get(label, 0)
        if label == UD:
            return ("The payment ended without a result from the bank, so there is no decline reason to act on. We have no "
                    "information on why these customers left.")
        if k < 30 or k / self.n < 0.001:
            return default
        self.concentration(label)
        key, seg, fs = self.where or (None, None, 0)
        if side == "Payment gateway" and self.intl_pattern():
            return "Part of the international card pattern described at the top, so a PG change is unlikely to fix it."
        if side == "Payment gateway" and "pg" in self.keys and label != "Not permitted to this merchant VPA":
            if key == "card_category" and seg == "INTERNATIONAL":
                return "Mostly international cards, so a PG change alone is unlikely to fix it."
            if key == "pg":
                o = self.pg_option()
                return (f"Moving some of this traffic from {o[1]} to {o[2]} may improve SR, to be confirmed after a trial." if o and o[1] == seg else
                        f"Sits mainly on {seg}, but no other PG does clearly better on the same traffic in this period.")
            if key:
                return f"Follows {on(key, seg).split(' ', 1)[-1] if key != 'amount_category' else 'Rs ' + str(seg)} more than any PG, so a PG change alone is unlikely to fix it."
            return "Spread across the PGs in proportion to their traffic, so no single PG to move away from."
        if side == "Customer's bank" and key in ("pg", "bank_seg"):
            n, s, _ = self.seg[key][seg]
            c = self.peer.get(key, {}).get(seg)
            if c and c[0] >= MIN_N and c[1] / c[0] - s / n >= 0.15:
                return (f"On {show(seg)} SR is {p1(s / n)} here against {p1(c[1] / c[0])} at MCC peers, so the setup of this route is "
                        "worth checking, not only the bank's decline.")
            if key == "pg":
                o = self.pg_option()
                if o and o[1] == seg:
                    return f"Seen mostly on {seg}. Moving some of this traffic to {o[2]} may improve SR, to be confirmed after a trial."
                return f"The customer's bank decides this. It is seen mostly on {seg}; the PG table shows how it compares."
        if label.startswith("OTP"):
            if key == "bank_seg":
                return f"Lost at the OTP step, mainly on {show(seg)}. The customer can retry or use another card."
            return "Lost at the OTP step, after the card details were accepted. The customer can retry."
        return default

    # ------------------------------------------------------------------ gap to MCC peers
    def gap_split(self, key):
        """(mix effect, own-performance effect, [(seg, mix, perf, share, peer share, sr, peer sr)]) or None."""
        pc = self.peer.get(key)
        if not pc or not self.pn:
            return None
        tn, rows = sum(v[0] for v in pc.values()) or 1, []
        cover = 0
        for seg in set(self.seg[key]) | set(pc):
            n, s, _ = self.seg[key].get(seg, (0, 0, 0))
            a, b, _ = pc.get(seg, (0, 0, 0))
            sh, psh = n / self.n, a / tn
            if a < MIN_N:      # peers do not use it: no benchmark
                continue
            cover += sh
            psr = b / a
            sr = s / n if n else psr
            rows.append((seg, (sh - psh) * (psr - self.psr), sh * (sr - psr), sh, psh, sr, psr))
        if cover < 0.9:
            return None
        return sum(r[1] for r in rows), sum(r[2] for r in rows), rows

    def rank_line(self) -> str:
        if self.mid_sr is None:
            return ""
        better, k = sum(1 for x in self.others if x > self.sr), len(self.others)
        who = ("none has a higher SR" if not better else "all have a higher SR" if better == k else
               f"{better} {'has' if better == 1 else 'have'} a higher SR")
        return f"Of the {k} merchants there with at least 200 {self.mode} attempts, {who}; the middle one is at {p1(self.mid_sr)}."

    def gap_story(self) -> list[str]:
        """Merchant vs MCC peers. Mix and performance always come from ONE split, so the parts never overlap."""
        if self.psr is None:
            return []
        gap, own = self.sr - self.psr, self.n / (self.n + self.pn)
        rank = self.rank_line()
        same = not differs(self.s, self.n, self.ps, self.pn, floor=0.02)
        word = "in line with" if same else f"{pp(gap)} {'below' if gap < 0 else 'above'}"
        out = [f"That is {word} the {p1(self.psr)} average of all other merchants in {self.mcc} on the same dates."]
        if rank:
            out.append(rank)
        if own > 0.4:
            return out + [f"This merchant alone is {own:.0%} of the MCC's {self.mode} attempts, so the peer average is only "
                          "indicative."]
        if self.mid_sr is not None and abs(self.psr - self.mid_sr) >= 0.15:
            return out + ["A few large merchants pull that average, so the middle merchant is the fairer comparison."]
        if same:
            return out
        sign = 1 if gap > 0 else -1
        # 1. does the gap survive without user drops?
        nd = pnd = None
        if self.n > self.ud and self.pn > self.pud:
            nd, pnd = self.s / (self.n - self.ud), self.ps / (self.pn - self.pud)
        ur, pur = self.ud / self.n, self.pud / self.pn
        if nd is not None and (ur - pur) * -sign >= 0.03:
            if (nd - pnd) * sign < 0.25 * abs(gap):
                out.append(f"The gap comes from user drops ({p1(ur)} here, {p1(pur)} at peers). On payments the customer "
                           f"completed, SR is {p1(nd)} here and {p1(pnd)} at peers, so declines are not the reason.")
                return out
            out.append(f"Part of the gap is user drops ({p1(ur)} here, {p1(pur)} at peers); without them SR is {p1(nd)} here "
                       f"and {p1(pnd)} at peers.")
        # 2. the one split that explains most: traffic mix first, then the segment that performs differently
        best = None
        for key in self.peer:
            g = self.gap_split(key)
            if not g:
                continue
            rows = [r for r in g[2] if is_real(r[0])]
            perf = [r for r in rows if 0.05 <= r[3] <= 0.85]
            pv = max((r[2] * sign for r in perf), default=0)
            score = max(g[0] * sign, pv) * (0.6 if key == "amount_category" else 1)
            if rows and score >= max(0.01, 0.25 * abs(gap)) and (best is None or score > best[0]):
                best = (score, key, g[0], rows, perf)
        if best:
            _, key, mix, rows, perf = best
            told = None
            if mix * sign >= max(0.01, 0.25 * abs(gap)):
                r = max(rows, key=lambda x: x[1] * sign)
                told = r[0]
                out.append(f"About {pp(min(mix * sign, abs(gap)))} of it comes from the type of traffic: {r[3]:.0%} of attempts here "
                           f"are {on(key, r[0])} against {r[4]:.0%} at peers, and that gets {p1(r[6])} at peers.")
            big = [r for r in rows if r[3] >= 0.05 and r[0] != told and differs(
                r[5] * r[3] * self.n, r[3] * self.n, r[6] * MIN_N * 100, MIN_N * 100)]
            r = max(big, key=lambda x: x[3]) if told and big else max(perf, key=lambda x: x[2] * sign, default=None)
            if r and (told or r[2] * sign >= max(0.01, 0.25 * abs(gap))):
                out.append(f"Like for like {on(key, r[0])}, SR is {p1(r[5])} here and {p1(r[6])} at peers.")
        if self.pfail:
            dif = sorted((((self.pfail.get(l, 0) / self.pfn - self.fail.get(l, 0) / self.n) * sign, l)
                          for l in set(self.fail) | set(self.pfail) if l != UD), reverse=True)
            dif = [(v, l) for v, l in dif[:2] if v >= 0.01]
            if dif:
                out.append(f"By failure reason, {'more' if gap < 0 else 'less'} is lost here to " + _join(
                    [f"{plain(l)} ({p1(self.fail.get(l, 0) / self.n)}, {p1(self.pfail.get(l, 0) / self.pfn)} at peers{self.pwin})"
                     for _, l in dif]) + ".")
        return out

    # ------------------------------------------------------------------ change inside the period
    def trend_story(self) -> str:
        g = self.d.group_by("Day").agg(pl.col("w").sum(), pl.col("is_success").sum()).sort("Day")
        days = [(r[0], int(r[1]), int(r[2])) for r in g.iter_rows()]
        if len(days) < 6:
            return ""
        best = None
        for i in range(3, len(days) - 1):
            a, b = days[:i], days[i:]
            n1, s1, n2, s2 = sum(x[1] for x in a), sum(x[2] for x in a), sum(x[1] for x in b), sum(x[2] for x in b)
            if min(n1, n2) >= 300 and differs(s1, n1, s2, n2, floor=0.04):
                z = abs(s1 / n1 - s2 / n2) * sqrt(n1 * n2 / (n1 + n2))
                if best is None or z > best[0]:
                    best = (z, b[0][0], n1, s1, n2, s2)
        if not best:
            srs = [(x[2] / x[1], x[0]) for x in days if x[1] >= MIN_N]
            if len(srs) < len(days):
                return ""
            lo, hi = min(srs), max(srs)
            if hi[0] - lo[0] < 0.06:
                return f"SR was steady through the period, between {p1(lo[0])} and {p1(hi[0])} on any day."
            return (f"No lasting change in the period, but daily SR moved between {p1(lo[0])} ({lo[1]:%d %b}) and "
                    f"{p1(hi[0])} ({hi[1]:%d %b}).")
        _, day, n1, s1, n2, s2 = best
        x, y = self.d.filter(pl.col("Day") < day), self.d.filter(pl.col("Day") >= day)
        down = s2 / n2 < s1 / n1
        out = f"SR {'fell' if down else 'rose'} from {p1(s1 / n1)} before {day:%d %b} to {p1(s2 / n2)} from that day on."
        f1, f2 = self._fails(x), self._fails(y)
        mv = sorted(((((f2.get(l, 0) / n2 - f1.get(l, 0) / n1) * (1 if down else -1)), l) for l in set(f1) | set(f2)), reverse=True)
        mv = [(v, l) for v, l in mv[:2] if v >= 0.01]
        if mv:
            out += f" What {'increased' if down else 'reduced'}: " + _join(
                [f"{plain(l)} ({p1(f1.get(l, 0) / n1)} to {p1(f2.get(l, 0) / n2)} of attempts)" for _, l in mv]) + "."
        return out + self._shift(x, y, n1, n2, down)

    def _shift(self, x, y, n1, n2, down) -> str:
        """What else moved on the same day: the type of traffic, or (at equal traffic) the PG it was sent to."""
        cell = "flow_seg" if self.mode == "UPI" else "card_category" if "Card" in self.mode else "bank_seg"
        if cell not in self.keys:
            return ""
        c1, c2 = self._counts(x, cell), self._counts(y, cell)
        mv = []
        for k in set(c1) & set(c2):
            d, sr = c2[k][0] / n2 - c1[k][0] / n1, self.seg[cell][k][1] / self.seg[cell][k][0]
            if is_real(k) and d >= 0.08 and (sr < self.sr) == down:
                mv.append((d, k, sr))
        if mv:
            _, k, sr = max(mv)
            return (f" The traffic also changed: {c1[k][0] / n1:.0%} of attempts were {on(cell, k)} before and "
                    f"{c2[k][0] / n2:.0%} after, and SR there is {p1(sr)}.")
        if "pg" not in self.keys:
            return ""

        def split(df):
            tot, part = {}, {}
            for c, q, w in df.group_by(pl.col(cell).cast(pl.Utf8), pl.col("pg").cast(pl.Utf8)).agg(pl.col("w").sum()).iter_rows():
                tot[c], part[(c, q)] = tot.get(c, 0) + w, w
            return tot, part
        (t1, s1), (t2, s2) = split(x), split(y)
        eff: dict = {}
        for c, q in set(s1) | set(s2):
            if t1.get(c) and t2.get(c) and is_real(q):
                eff[q] = eff.get(q, 0) + t2[c] / n2 * (s2.get((c, q), 0) / t2[c] - s1.get((c, q), 0) / t1[c])
        if not eff or max(eff.values()) < 0.1:
            return ""
        q = max(eff, key=eff.get)
        a, b = self._counts(x, "pg").get(q, (0, 0, 0)), self._counts(y, "pg")[q]
        out = (f" Routing changed at the same time: {q} went from {a[0] / n1:.0%} to {b[0] / n2:.0%} of attempts, "
               f"with SR {p1(b[1] / b[0])} on it.")
        rest_n = n2 - b[0]
        rest = (int(y["is_success"].sum()) - b[1]) / rest_n if rest_n >= MIN_N else None
        if rest is not None and (b[1] / b[0] >= rest) == down:      # moves SR the other way, so it is not the reason
            out += (f" The other PGs were at {p1(rest)} in those days, so this change is unlikely to be the reason for the "
                    f"{'fall' if down else 'rise'}.")
        elif down and b[1] / b[0] < self.sr:
            out += " Going back to the earlier routing may recover SR, to be confirmed after a trial."
        return out

    def intl_pattern(self) -> str:
        """Large volume of foreign cards with almost no success: the usual shape of card testing."""
        x = self.seg.get("card_category", {}).get("INTERNATIONAL")
        if not x or x[0] < 300 or x[0] / self.n < 0.4 or x[1] / x[0] >= 0.1:
            return ""
        n, s, _ = x
        dn, ds, _ = self.seg["card_category"].get("DOMESTIC", (0, 0, 0))
        i = self.d.filter(pl.col("card_category") == "INTERNATIONAL")
        out = f"{n / self.n:.0%} of attempts ({n:,}) are on cards issued outside India, where SR is {p1(s / n)}."
        if dn >= 30:
            out += f" Cards issued in India are at {p1(ds / dn)} ({dn:,} attempts)."
        burst = False
        g = {r[0]: int(r[1]) for r in i.group_by("Day").agg(pl.col("w").sum()).iter_rows()}
        days = sorted(self.d["Day"].unique().to_list())
        for k in range(1, len(days)):
            before = sorted(g.get(q, 0) for q in days[:k])
            after = [g.get(q, 0) for q in days[k:]]
            if g.get(days[k], 0) >= 5 * max(before[-1], 10):
                out += (f" These foreign-card attempts went from about {sum(before) / len(before):,.0f} a day to about "
                        f"{sum(after) / len(after):,.0f} a day from {days[k]:%d %b}.")
                burst = True
                break
        bk = {r[0]: int(r[1]) for r in i.group_by(pl.col("bank_seg").cast(pl.Utf8)).agg(pl.col("w").sum()).iter_rows() if is_real(r[0])}
        cc = i["cardcountry"].cast(pl.Utf8).n_unique() if "cardcountry" in i.columns else 0
        small = int(i.filter(pl.col("amount_category").cast(pl.Utf8) == "0-1k")["w"].sum()) / n
        if bk and max(bk.values()) / n >= 0.5:
            b = max(bk, key=bk.get)
            out += f" One issuer, {b}, is {bk[b] / n:.0%} of them" + (f", and {small:.0%} are up to Rs 1,000." if small >= 0.8 else ".")
        elif len(bk) >= 20:
            out += f" They come from {len(bk):,} issuers in {cc} countries" + (f", and {small:.0%} are up to Rs 1,000." if small >= 0.8 else ".")
        one = bool(bk) and max(bk.values()) / n >= 0.5
        if s / n >= 0.05 or not (burst or one or (small >= 0.8 and len(bk) >= 20)):     # low SR alone is not card testing
            return out + (" These attempts are the main reason the overall SR is low. The data does not show whether they are "
                          "real customers paying from abroad.")
        return out + (" This pattern suggests automated card testing rather than customers failing to pay, so the overall SR "
                      "does not describe real customers. A risk check on these attempts, and on whether the merchant needs "
                      "international cards, may help.")

    def intl_share(self, pg) -> float:
        if "Card" not in self.mode or "card_category" not in self.d.columns:
            return 0.0
        x = self.d.filter(pl.col("pg").cast(pl.Utf8) == pg)
        return int(x.filter(pl.col("card_category") == "INTERNATIONAL")["w"].sum()) / max(int(x["w"].sum()), 1)

    def foreign_pg(self, pg) -> bool:
        """The PG gets far more international cards than the other PGs, so the card origin explains its SR."""
        a = self.intl_share(pg)
        if a < 0.5:
            return False
        n = self.seg["pg"][pg][0]
        tot = self.seg.get("card_category", {}).get("INTERNATIONAL", (0, 0, 0))[0]
        return self.n - n < MIN_N or a - (tot - a * n) / (self.n - n) >= 0.2

    def foreign_line(self, pg) -> str:
        n, s, _ = self.seg["pg"][pg]
        x = self.d.filter((pl.col("card_category") == "INTERNATIONAL") & (pl.col("pg").cast(pl.Utf8) != pg))
        on_, os_ = int(x["w"].sum()), int(x["is_success"].sum())
        t = (f"{pg} ({p1(s / n)}, {n / self.n:.0%} of attempts): {self.intl_share(pg):.0%} of its attempts are international cards, "
             "so its lower SR reflects the cards it gets more than the PG itself.")
        if on_ >= MIN_N:
            t += f" International cards on the other PGs get {p1(os_ / on_)}."
        else:
            t += " Too few international cards went to other PGs to compare."
        return t

    def no_drop_pgs(self) -> list[str]:
        """PGs that record no user drops at all while the others do: their SR without user drops is not comparable."""
        segs = {k: v for k, v in self.seg.get("pg", {}).items() if is_real(k) and v[0] >= 300}
        rest = [v for v in segs.values() if v[2]]
        if not rest or sum(v[2] for v in rest) / sum(v[0] for v in rest) < 0.02:
            return []
        return [k for k, v in segs.items() if v[2] == 0]

    def zero_lines(self) -> list[str]:
        """Routes or UPI types where nothing succeeded: a setup question, so it is told first."""
        out, self.zero = [], set()
        dims = ["paymentmode"] if self.mode == "UPI" else []
        dims += ["pg"] if "pg" in self.keys else ["bank_seg"] if self.mode == "Net Banking" else []
        for key in dims:
            segs = self.seg.get(key) or (self._counts(self.d, key) if key in self.d.columns else {})
            for seg, (n, s, ud) in sorted(segs.items(), key=lambda x: -x[1][0]):
                if s or n - ud < 30 or not is_real(seg) or (key == "paymentmode" and seg not in UPI_TYPE):
                    continue
                if key == "pg" and self.intl_share(seg) >= 0.5:
                    continue
                self.zero.add(seg)
                x = self.d.filter(pl.col(key).cast(pl.Utf8) == seg)
                f = {r[0]: int(r[1]) for r in x.group_by("fail_label").agg(pl.col("w").sum()).iter_rows() if r[0] and r[0] != UD}
                lab = max(f, key=f.get)
                name = UPI_TYPE.get(seg, show(seg))
                t = (f"None of the {n:,} {name} attempts succeeded, from {x['Day'].min():%d %b} to {x['Day'].max():%d %b}. "
                     f"The main reason recorded is {plain(lab)} ({f[lab]:,}).")
                c = self.peer.get(key, {}).get(seg)
                if c and c[0] >= MIN_N and c[1]:
                    t += (f" MCC peers get {p1(c[1] / c[0])} on the same {KEY_NAME[key]}, which points to this merchant's setup on this "
                          f"route more than to customers. Correcting it may add up to {pp(n * c[1] / c[0] / self.n)} to {self.mode} SR, "
                          "to be confirmed after a test payment.")
                elif seg == "UPI_PPI" and lab.startswith("Credit failed"):
                    t += (" In past cases with this error, wallet payments were switched off on the merchant's UPI terminal. If the "
                          f"merchant should accept wallets, switching them on may add up to {pp(n / self.n)} to UPI SR, to be "
                          "confirmed after a test payment.")
                else:
                    t += " A route with no success at all points to its setup more than to customers, so the setup is worth checking."
                out.append(t)
        return out[:3]

    def same_traffic(self, a):
        """The main traffic of PG `a` and the best other PG on that same traffic: (name, share, a's counts, b, b's counts)."""
        cell = ["flow_seg"] if self.mode == "UPI" else ["cardtype", "card_category"]
        g: dict = {}
        for r in self.d.group_by([pl.col(c).cast(pl.Utf8) for c in cell + ["pg"]]).agg(
                pl.col("w").sum(), pl.col("is_success").sum(), pl.col("is_userdrop").sum()).iter_rows():
            g.setdefault(tuple(r[:-4]), {})[r[-4]] = (int(r[-3]), int(r[-2]), int(r[-1]))
        c = max((k for k in g if a in g[k]), key=lambda k: g[k][a][0])
        cand = {b: v for b, v in g[c].items() if b != a and is_real(b) and b.upper() not in DEPRECATED_PGS and v[0] - v[2] >= 300}
        b = max(cand, key=lambda x: cand[x][1] / cand[x][0]) if cand else None
        return " ".join(show(x) for x in c if x), g[c][a][0] / self.seg["pg"][a][0], g[c][a], b, cand.get(b)

    def drop_gap(self, a):
        """Same traffic, but customers leave more often on PG `a`: told as an open question, with a trial as the test."""
        what, _, (na, sa, ua), b, v = self.same_traffic(a)
        if not b or a in self.no_drop_pgs() or b in self.no_drop_pgs() or min(na, v[0]) < 1000:
            return None
        nb, sb, ub = v
        if sb / nb <= sa / na or not differs(sa, na, sb, nb) or differs(sa, na - ua, sb, nb - ub, floor=0.01):
            return None
        return (na * (sb / nb - sa / na) / self.n,
                f"On {what}, {b} gets {p1(sb / nb)} against {p1(sa / na)} on {a}. Without user drops they are close "
                f"({p1(sb / (nb - ub))} and {p1(sa / (na - ua))}), so the gap is in user drops ({p1(ub / nb)} and {p1(ua / na)}) and not "
                f"in declines. The data does not show why more customers leave on {a}; a small trial on {b} may show whether the "
                "PG plays a part.")

    def top_drop_gap(self) -> str:
        """The drop gap between PGs, when it is worth at least 0.5 pp of the mode's SR."""
        if "pg" not in self.keys or self.mode == "Net Banking":
            return ""
        gaps = [g for k, v in self.seg["pg"].items() if is_real(k) and v[0] >= 1000 and (g := self.drop_gap(k))]
        return max(gaps)[1] if gaps and max(gaps)[0] >= 0.005 else ""

    def drag(self) -> str:
        """The one segment without which SR would be clearly higher."""
        best = None
        for key in [k for k in self.keys if self.base[k][0] == self.n]:
            for seg, (n, s, _) in self.seg[key].items():
                rn, rs = self.n - n, self.s - s
                if n / self.n > 0.6 or not is_real(seg) or n < MIN_N or rn < max(MIN_N, 0.15 * self.n) or not differs(s, n, rs, rn):
                    continue
                g = rs / rn - self.sr
                if key == "pg" and self.foreign_pg(seg):     # the card origin is the reason, not the PG
                    continue
                if g >= 0.03 and (best is None or g > best[0]):
                    best = (g, key, seg, n, s, rs / rn)
        if not best:
            return ""
        _, key, seg, n, s, rest = best
        why = self.drivers(key, seg, True)
        out = (f"What pulls SR down most is the {n / self.n:.0%} of attempts {on(key, seg)}, where SR is {p1(s / n)}. "
               f"Everything else is at {p1(rest)}." + (f" More is lost there to {why}." if why else ""))
        return out

    # ------------------------------------------------------------------ what may help
    def pg_option(self):
        """Best like-for-like PG move: both PGs compared on the same flow (UPI) or same network and origin (cards).
        The better PG must carry real volume next to the other one and also win once user drops are left out."""
        if "pg" not in self.keys or self.mode == "Net Banking":
            return None
        cell = ["flow_seg"] if self.mode == "UPI" else ["cardtype", "card_category"]
        cells: dict = {}
        for r in self.d.group_by([pl.col(c).cast(pl.Utf8) for c in cell + ["pg"]]).agg(
                pl.col("w").sum(), pl.col("is_success").sum(), pl.col("is_userdrop").sum()).iter_rows():
            if is_real(r[-4]):
                cells.setdefault(tuple(r[:-4]), []).append((r[-4], int(r[-3]), int(r[-2]), int(r[-1])))
        best = None
        for c, lst in cells.items():
            for a, na, sa, ua in lst:
                for b, nb, sb, ub in lst:
                    if a == b or b.upper() in DEPRECATED_PGS or min(na - ua, nb - ub) < 300 or nb < 0.05 * na:
                        continue
                    if sb / nb > sa / na and sb / (nb - ub) > sa / (na - ua) and differs(sa, na, sb, nb) and differs(
                            sa, na - ua, sb, nb - ub, floor=0.01):
                        gain = na * (sb / nb - sa / na) / self.n
                        if gain >= 0.005 and (best is None or gain > best[0]):
                            best = (gain, a, b, c, sa / na, sb / nb, na, nb, sa / (na - ua), sb / (nb - ub))
        return best

    def option_line(self) -> str:
        o = self.pg_option()
        if not o:
            return ""
        gain, a, b, c, ra, rb, na, nb, da, db = o
        return (f"Like for like on {' '.join(show(x) for x in c if x)}, {b} gets {p1(rb)} ({nb:,} attempts) against {p1(ra)} on {a} ({na:,})"
                + (". " if {a, b} & set(self.no_drop_pgs()) or da == ra or db == rb else
                   f"; without user drops {p1(db)} against {p1(da)}. ")
                + f"Moving some of this traffic to {b} may improve {self.mode} SR by up to {pp(gain)}, to be confirmed after a trial.")

    def help_story(self) -> list[str]:
        out = []
        if self.option_line():
            out.append(self.option_line())
        elif self.top_drop_gap():
            out.append(self.top_drop_gap())
        f = self.seg.get("flow_seg", {})
        if self.mode == "UPI" and "INTENT" in f and "COLLECT" in f:
            (ni, si, ui), (nc, sc, uc) = f["INTENT"], f["COLLECT"]
            if min(ni, nc) >= 300 and nc / self.n >= 0.05 and si / ni > sc / nc and differs(si, ni, sc, nc):
                out.append(f"Intent gets {p1(si / ni)} against {p1(sc / nc)} on collect, and collect is {nc / self.n:.0%} of "
                           f"attempts. Requesting the merchant to show intent first may improve SR: if half of the collect "
                           f"customers paid through intent at the same rate, UPI SR may go up by about "
                           f"{pp(0.5 * nc / self.n * (si / ni - sc / nc))}.")
        return out

    # ------------------------------------------------------------------ one-line readings under a table
    def reading(self, key) -> list[str]:
        """What stands out in one split: the segments that move the overall SR most, or that nothing does."""
        segs = {k: v for k, v in self.seg.get(key, {}).items() if is_real(k) and v[0] >= MIN_N}
        name = KEY_NAME.get(key, key)
        if not segs:
            return []
        if len(segs) == 1 or max(v[0] for v in segs.values()) / self.n >= 0.9:
            k = max(segs, key=lambda x: segs[x][0])
            return [f"{'Rs ' if key == 'amount_category' else ''}{show(k)} {'carry' if show(k).endswith('cards') else 'carries'} {segs[k][0] / self.n:.0%} of attempts, "
                    f"so there is no second {name} large enough to compare with. {self.peer_line(key, k)}".strip()]
        hits = []
        for k, (n, s, _) in segs.items():
            rn, rs = self.n - n, self.s - s
            if rn >= MIN_N and s / n < rs / rn and differs(s, n, rs, rn):
                hits.append((rs / rn - self.sr, k))
        hits = sorted((h for h in hits if h[0] >= 0.002), reverse=True)[:2]
        if hits:
            return [self.foreign_line(k) if key == "pg" and self.foreign_pg(k) else
                    f"{'Rs ' if key == 'amount_category' else ''}{show(k)} ({p1(segs[k][1] / segs[k][0])}, "
                    f"{segs[k][0] / self.n:.0%} of attempts): {self.seg_note(key, k)}" for _, k in hits]
        lo, hi = (f(segs, key=lambda k: segs[k][1] / segs[k][0]) for f in (min, max))
        a, b = segs[lo][1] / segs[lo][0], segs[hi][1] / segs[hi][0]
        rs = "Rs " if key == "amount_category" else ""
        if b - a < 0.03:
            return [f"SR is about the same for every {name} with at least {MIN_N} attempts ({p1(a)} to {p1(b)})."]
        return [f"For each {name} with at least {MIN_N} attempts, SR runs from {p1(a)} ({rs}{show(lo)}, {att(segs[lo][0])}) to {p1(b)} "
                f"({rs}{show(hi)}, {att(segs[hi][0])}). No single {name} pulls the overall SR down by much."]

    def pg_reading(self) -> list[str]:
        segs = {k: v for k, v in self.seg.get("pg", {}).items() if is_real(k) and v[0] >= max(MIN_N, 0.03 * self.n)}
        if len(segs) < 2:
            return self.reading("pg")
        lo, hi = min(segs, key=lambda k: segs[k][1] / segs[k][0]), max(segs, key=lambda k: segs[k][1] / segs[k][0])
        a, b = segs[lo], segs[hi]
        if b[1] / b[0] - a[1] / a[0] < 0.03 or not differs(a[1], a[0], b[1], b[0]):
            out = [self.top_drop_gap() or f"The main PGs perform about the same ({lo} {p1(a[1] / a[0])}, {hi} {p1(b[1] / b[0])}), so the PG is not "
                   "what holds SR back."]
        else:
            out = self.reading("pg")
            if any(self.foreign_pg(k) for k in segs):
                pass            # the card origin line already explains the difference
            elif self.pg_option() is None and self.mode != "Net Banking":
                what, share, (na, sa, _), b, v = self.same_traffic(lo)
                gap = self.drop_gap(lo)
                if gap:
                    out.append(gap[1])
                elif b is None:
                    out.append(f"{share:.0%} of {lo}'s attempts are {what}, and no other PG gets enough of these to compare, so the data "
                               "does not show whether the PG or the type of payment is behind it.")
                else:
                    out.append(f"On {what}, {b} gets {p1(v[1] / v[0])} against {p1(sa / na)} on {lo}, so moving this traffic is "
                               "unlikely to change SR much." if not differs(sa, na, v[1], v[0]) or v[1] / v[0] < sa / na else
                               f"On {what}, {b} gets {p1(v[1] / v[0])} against {p1(sa / na)} on {lo}, but on limited traffic "
                               f"({v[0]:,} and {na:,} attempts).")
        if self.option_line():      # the same line as in the summary, so the two never disagree
            out = [x.replace(" No single PG pulls the overall SR down by much.", "") for x in out
                   if not x.startswith("The main PGs")] + [self.option_line()]
        nd = self.no_drop_pgs()
        if nd:
            out.append(f"{_join(nd)} {'records' if len(nd) == 1 else 'record'} no user drops, so customers who leave are counted "
                       "in the failures there. Compare PGs on SR, not on SR excl. user drops.")
        return out

    def app_note(self, app) -> str:
        n, s, ud = self.seg["app"][app]
        if n < MIN_N:
            return f"Only {att(n)}, too few to read a pattern."
        a = self.d.filter(pl.col("app").cast(pl.Utf8) == app)
        if app == "App not recorded":
            if ud / n >= 0.95:
                return (f"{ud / max(self.ud, 1):.0%} of all UPI user drops sit here. The app name is recorded only when the app sends "
                        "a response, so for customers who left we cannot say whether they opened an app.")
            t = f"No app name was recorded for these payments ({s:,} of them succeeded), so they cannot be split by app."
            if "pg" in self.keys:
                c = self._counts(a, "pg")
                k = max(c, key=lambda x: c[x][0])
                t += f" {c[k][0] / n:.0%} of them ran on {k}."
            return t
        note = self.seg_note("app", app)
        if "Once user drops" in note:       # apps only appear after the drop point, so this adds nothing here
            note = note.split(" Once user drops")[0]
        mine, allf = self._counts(a, "flow_seg"), self.seg.get("flow_seg", {})
        rest_n, rest_s = self.base["app"][0] - n, self.base["app"][1] - s
        if rest_n >= MIN_N and "COLLECT" in mine and "INTENT" in allf and mine["COLLECT"][0] / n >= 0.2:
            cs = mine["COLLECT"][0] / n
            rc = (allf["COLLECT"][0] - mine["COLLECT"][0]) / rest_n
            i, oi = mine.get("INTENT", (0, 0, 0)), allf["INTENT"]
            low = s / n < rest_s / rest_n and differs(s, n, rest_s, rest_n)
            c = mine["COLLECT"]
            if low and cs - rc >= 0.15:
                note += f" {cs:.0%} of its attempts are collect ({rc:.0%} on other apps) and collect gets {p1(c[1] / c[0])} here."
                if i[0] >= MIN_N and oi[0] > i[0]:
                    note += f" On intent it gets {p1(i[1] / i[0])}, against {p1((oi[1] - i[1]) / (oi[0] - i[0]))} on other apps."
        return note

    def day_note(self, day) -> str:
        k = str(day)
        n, s, _ = self.seg["Day"][k]
        rn = self.n - n
        if n < MIN_N or rn < MIN_N or not differs(s, n, self.s - s, rn, floor=0.05):
            return f"Only {n:,} attempts, so SR can swing." if n < MIN_N else ""
        low = s / n < (self.s - s) / rn
        why = self.drivers("Day", k, low)
        return f"{pp(s / n - (self.s - s) / rn)} {'below' if low else 'above'} the other days." + (
            f" {'More' if low else 'Less'} is lost to {why}." if why else "").replace("of attempts here", "of attempts")

    def story(self) -> list[str]:
        """The paragraph a reader should be able to forward without a follow-up question."""
        if not self.n:
            return []
        f = int(self.d["is_failed"].sum())
        pend, exp = self.n - self.s - self.ud - f, self.ud - self.fail.get(UD, 0)
        out = [f"{self.mode} SR is {p1(self.sr)}: of {self.n:,} attempts, {self.s:,} succeeded, {self.ud:,} "
               f"({p1(self.ud / self.n)}) are user drops and {f:,} ({p1(f / self.n)}) failed"
               + (f"; {pend:,} {'has' if pend == 1 else 'have'} no final status yet." if pend > 0 else ".")]
        if exp >= max(20, 0.002 * self.n):
            out[0] += f" {exp:,} of the user drops are collect requests that expired, which some PGs record as a drop."
        if self.n < MIN_N:
            return out + ["The volume is too low to read a pattern from this mode."]
        if self.ud / self.n >= 0.03:
            out[0] += f" Without user drops, SR is {p1(self.s / (self.n - self.ud))}."
        intl = self.intl_pattern()
        out.append(intl)
        out += self.zero_lines()
        out.append(" ".join(self.gap_story()))
        out.append("" if intl else self.drag())
        top = [(l, w) for l, w in self.fail.items() if w / self.n >= 0.01 and l != UD][:3]
        if top:
            t = "Apart from user drops, the largest losses are " if len(top) > 1 else "Apart from user drops, the largest loss is "
            t += _join([f"{plain(l)} ({p1(w / self.n)} of attempts)" for l, w in top]) + "."
            for l, _ in top:
                c = self.concentration(l)
                if c:
                    t += f" Of the {plain(l)} cases, " + c[0].lower() + c[1:].replace("of these are ", "are ", 1)
                    break
            out.append(t + (" " + g if (g := self.generic_line()) else ""))
        out.append("" if " a day to about " in intl else self.trend_story())
        out += self.help_story()
        return [x for x in out if x]
