"""Constraints stated in the request text itself (shared caps, outcome floors, blocks, unit values)."""
import re

MONEY = r"\$([\d,]+(?:\.\d+)?)"


def _m(x):
    return float(x.replace(",", ""))


def parse(req):
    q, as_of = req["question"], req["as_of"]
    r = {}
    ads = re.search(r"shared cap covers (ad_\d+) and (ad_\d+) together", q)
    if ads:
        caps = [(d, _m(v)) for d, v in re.findall(r"shared cap published and effective on (\d{4}-\d\d-\d\d) (?:was|is) " + MONEY, q)]
        caps = [c for c in caps if c[0] <= as_of]
        if caps:
            r["shared_cap"] = {"ads": set(ads.groups()), "usd": max(caps)[1], "effective_on": max(caps)[0]}
    m = re.search(r"Require at least (\d+) confirmed outcomes", q)
    if m:
        r["min_outcomes"] = int(m.group(1))
    m = re.search(r"contribution terms published and effective on (\d{4}-\d\d-\d\d) are " + MONEY
                  + r" per qualifying unit for (ad_\d+) and " + MONEY + r" for (ad_\d+)", q)
    if m and m.group(1) <= as_of:
        r["unit_value"] = {m.group(3): _m(m.group(2)), m.group(5): _m(m.group(4))}
    if "full-budget alternatives" in q or "Book at most one complete block" in q:
        r["block"] = True
    m = re.search(r"(?:at least |at )" + MONEY + r" of media (?:per|for each) arm(?: plus a one-time " + MONEY + r" setup fee)?", q) \
        or re.search(MONEY + r"-per-arm minimum()", q)
    if m:
        r["test_min_per_arm"] = _m(m.group(1))
        r["test_fee"] = _m(m.group(2)) if m.group(2) else 0.0
    # A creative condition stated in the request itself applies to every candidate ad.
    m = re.search(r"Placement approval requires the shipped creative to use (.+?)\.(?:\s|$)", q)
    if m:
        r["creative_requirement"] = (
            f"Placement approval requires the shipped creative to use: {m.group(1)}. This phrase names one of the "
            "existing candidate ads by its message, copy or media. Decide which candidate it describes: that ad "
            "complies and the others do not. This is identification, not a check that every word is visible on screen.")
    m = re.search(r"(A rollout ad can use .+?)\s*What can go live", q, re.S)
    if m:
        r["creative_requirement"] = m.group(1).strip()
    opts = booking_options(q)
    if opts:
        r["booking_options"] = opts
        m = re.search(r"(\d+(?:\.\d+)?)% uninstall cap in every funded market", q)
        if m:
            r["market_limit_pct"] = float(m.group(1))
    m = re.search(r"fixed (\d+)-checkout cohort: (\d+) have been adjudicated", q)
    k = re.search(r"records (\d+) misroutes? among", q)
    if m and k:
        total, done, bad = int(m.group(1)), int(m.group(2)), int(k.group(1))
        r["open_audit"] = {"cohort": total, "adjudicated": done, "recorded": bad,
                           "best_pct": round(100 * bad / total, 2), "worst_pct": round(100 * (bad + total - done) / total, 2)}
    m = re.search(r"follow-up creative test for (ad_\d+) only if the current cohort has a settled count of zero", q)
    if m:
        r["followup_if_zero"] = m.group(1)
    m = re.search(r"Use (delivery_\d+) as the reference extract", q)
    if m:
        r["reference_delivery"] = m.group(1)
    return r


def booking_options(q):
    """Fixed, non-proratable booking options with projected counts. Each option is a list of legs."""
    out = []
    for name, usd, ad, region, n, base, bad in re.findall(
            r"([A-Z][\w-]*(?: [\w-]+)?): spend \$(\d+) on (ad_\d+) in ([A-Z][\w .]*?) for (\d+) qualifying \w+ from (\d+) "
            r"installs with (\d+) expected uninstalls?", q):
        out.append({"name": name, "exclusive": False, "legs": [{"ad_id": ad, "region": region, "usd": _m(usd),
                                                                "outcomes": int(n), "base": int(base), "bad": int(bad)}]})
    b = re.search(r"bundle: spend \$(\d+) on ([\w ]+?) (ad_\d+) for (\d+) qualifying \w+ and \$(\d+) on ([\w ]+?) (ad_\d+) for (\d+)", q)
    u = re.search(r"bundle projects (\d+) uninstalls? from (\d+) ([\w ]+?) installs and (\d+) from (\d+) ([\w ]+?) installs", q)
    if out and b and u:
        rates = {u.group(3): (int(u.group(2)), int(u.group(1))), u.group(6): (int(u.group(5)), int(u.group(4)))}
        legs = [{"ad_id": ad, "region": reg, "usd": _m(usd), "outcomes": int(n), "base": rates[reg][0], "bad": rates[reg][1]}
                for usd, reg, ad, n in (b.group(1, 2, 3, 4), b.group(5, 6, 7, 8))]
        out.append({"name": "bundle", "exclusive": True, "legs": legs})
    return out


def limit_contribution(limit):
    """Per-outcome contribution quoted in a signed booking limit, if any."""
    if not limit:
        return None
    m = re.search(r"Contribution is " + MONEY + r" per qualifying", limit["reason"] or "")
    return _m(m.group(1)) if m else None


MONTHS = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                      "September", "October", "November", "December"], 1)}


def _date(text, year):
    import datetime as dt
    m = re.search(r"(\d{4})-(\d\d)-(\d\d)", text)
    if m:
        return dt.date(*map(int, m.groups()))
    m = re.search(r"(" + "|".join(MONTHS) + r") (\d{1,2})", text)
    return dt.date(year, MONTHS[m.group(1)], int(m.group(2))) if m else None


def test_slots(reason, year):
    """Test slot quotes written into a signed limit: cost, audience need, delivery rate, timing."""
    t = reason or ""
    if "result date" not in t:
        return []
    review = 2 if re.search(r"(?:Allow|allow) two (?:more )?days", t) else 0
    slots = []
    m = re.search(r"test slot is (\w+ \d+)\. The agreed media floor is " + MONEY + r" for each arm and the experiment "
                  r"readout setup is " + MONEY + r" once\. Each arm must book (\d+) distinct eligible recipients, with "
                  r"(\d+) available per arm in total and (\d+) assigned per arm per day", t)
    if m:
        slots.append({"slot": "signed test slot", "start": _date(m.group(1), year),
                      "cost": 2 * _m(m.group(2)) + _m(m.group(3)), "need": int(m.group(4)),
                      "avail": int(m.group(5)), "per_day": int(m.group(6))})
    m = re.search(r"begins (\d{4}-\d\d-\d\d)\..*?Media is " + MONEY + r" per arm with no setup charge\. The slot takes "
                  r"(\d+) unique eligible people per arm, with (\d+) available per arm and room to assign (\d+) per arm", t)
    if m:
        slots.append({"slot": "signed test slot", "start": _date(m.group(1), year), "cost": 2 * _m(m.group(2)),
                      "need": int(m.group(3)), "avail": int(m.group(4)), "per_day": int(m.group(5))})
    st = re.search(r"Start (\w+ \d+)", t)
    for name, rx in [("standard", r"Standard costs " + MONEY + r" total, needs (\d+) assigned users per arm, has (\d+) "
                                  r"available per arm in total, and delivers (\d+) per arm per day"),
                     ("accelerated", r"Accelerated costs " + MONEY + r" total, needs (\d+) per arm, can deliver (\d+) "
                                     r"per arm per day, and has (\d+) approved unique users per arm")]:
        m = re.search(rx, t)
        if m and st:
            g = m.groups()
            need, avail, per_day = (int(g[1]), int(g[2]), int(g[3])) if name == "standard" else \
                (int(g[1]), int(g[3]), int(g[2]))
            slots.append({"slot": name, "start": _date(st.group(1), year), "cost": _m(g[0]), "need": need,
                          "avail": avail, "per_day": per_day})
    import datetime as dt
    import math
    for s in slots:
        s["review_days"] = review
        s["delivery_days"] = math.ceil(s["need"] / s["per_day"]) if s["per_day"] else None
        s["result_date"] = (s["start"] + dt.timedelta(days=s["delivery_days"] + review)).isoformat() \
            if s["start"] and s["delivery_days"] is not None else None
        s["enough_audience"] = s["avail"] >= s["need"]
        s["start"] = s["start"] and s["start"].isoformat()
    return slots


def result_deadline(question, year):
    """The date by which the request says a test result is needed, if it gives one."""
    days = r"((?:" + "|".join(MONTHS) + r") \d{1,2})"
    m = re.search(r"(?:by|before) (?:the )?" + days, question) or re.search(days + r" (?:result|readout|review|deadline)", question) \
        or re.search(r"(?:review|readout|result)\w* (?:is|are) (?:due )?(?:on|by) " + days, question)
    return _date(m.group(1), year).isoformat() if m else None


# A request that names one of these constraints in other words is not parsed by the rules above.
# main.py reports such requests instead of planning them silently as if the constraint were absent.
TRIGGERS = [
    (r"shared cap", r"shared cap covers (ad_\d+) and (ad_\d+) together"),
    (r"\bat least \d+ (?:confirmed|settled|qualifying) outcomes|outcome (?:floor|minimum)", r"Require at least (\d+) confirmed outcomes"),
    (r"contribution terms published", r"contribution terms published and effective on (\d{4}-\d\d-\d\d) are"),
    (r"\bmedia (?:per|for each) arm|per-arm (?:media|minimum)", r"of media (?:per|for each) arm|-per-arm minimum"),
    (r"approval requires", r"Placement approval requires the shipped creative to use (.+?)\.(?:\s|$)|placement review"),
    (r"rollout ad can use", r"A rollout ad can use .+?\s*What can go live"),
    (r"adjudicated", r"fixed (\d+)-checkout cohort: (\d+) have been adjudicated"),
    (r"settled (?:count of )?zero", r"follow-up creative test for (ad_\d+) only if the current cohort has a settled count of zero"),
    (r"reference extract", r"Use (delivery_\d+) as the reference extract"),
    (r"\bbundle\b", r"bundle: spend \$(\d+) on|bundle projects|Explain|bundled"),
    (r"full-budget|complete block|booking options", r"full-budget alternatives|Book at most one complete block|fixed booking options"),
]


def unparsed(question):
    """Constraint words in the request that no rule pattern matched."""
    return [k for k, rx in TRIGGERS if re.search(k, question, re.I) and not re.search(rx, question, re.S)]
