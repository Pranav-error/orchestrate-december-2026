"""Evaluator checks that start from the records and the request, not from fields the plan wrote about itself.

Called by evaluate_plans.check_case. Nothing here is used by the agent or the engine.
"""
import datetime as dt
import json
import re
from pathlib import Path

import data

STOP = {"on", "in", "at", "the", "and", "with", "for", "from", "that", "this", "over", "into", "image", "video", "shows",
         "opening", "copy", "caption", "line", "cta", "current", "today", "approved", "same", "only", "ad", "its", "your", "you"}
REVIEWED = json.load(open(Path(__file__).resolve().parent.parent / "manual_review.json", encoding="utf-8"))["reviews"]
CATALOG = json.load(open(Path(__file__).resolve().parent.parent / "creative_catalog.json", encoding="utf-8"))
MONTH = {m: i + 1 for i, m in enumerate("January February March April May June July August September October November "
                                        "December".split())}


def _f(x):
    return f"{float(x):.2f}".rstrip("0").rstrip(".")


def _words(t):
    return {w for w in re.findall(r"[a-z0-9]{3,}", (t or "").lower())} - STOP


def reviewed_verdict(ad, requirement):
    """The coding agent's own viewing of this ad against this requirement, kept apart from the run's model verdict."""
    r = next((r for r in REVIEWED if r["ad"] == ad and r["requirement"] in requirement), None)
    return None if r is None else r["complies"]


def blocks(q, truth, ad_limit, got, budget):
    """Indivisible bookings: recompute each block's projection and require the best passing one at its signed price."""
    out, best = [], None
    for k, t in truth.items():
        price = ad_limit(k[1], k[0], q["as_of"])
        if not price or price > budget or not t["spend"] or not t["ok"]:
            continue
        n = int(price / t["spend"] * t["outcomes"] + 1e-9)
        value = n
        if q["objective"] == "net_value":
            notes = [l for l in data.limits(k[1]) if l["ad_id"] == k[0] and l["effective_on"] <= q["as_of"]
                     and "Signed" in l["reason"] and "Contribution is $" in l["reason"]]
            if not notes:
                continue
            each = float(re.search(r"Contribution is \$([\d.]+\d)", max(notes, key=lambda l: l["effective_on"])["reason"]).group(1))
            value = n * (each - float(q["incentive_cost_usd"] or 0)) - price
        if value > 0 and (best is None or value > best[0] + 1e-9):
            best = (value, k, price)
    if best and best[1] not in got:
        out.append(f"the best passing block is {best[1][0]} (projected {best[0]:.2f}), but it is not booked")
    if len(got) > 1:
        out.append("more than one indivisible block is booked")
    for k, usd in got.items():
        price = ad_limit(k[1], k[0], q["as_of"])
        if price is not None and abs(usd - price) > 0.01:
            out.append(f"{k[0]} is an indivisible block at ${_f(price)}, but ${_f(usd)} is booked")
    return out


def options(q, got):
    """Fixed booking options: each funded amount must be a price printed for that ad in the request."""
    out = []
    for (ad, _), usd in got.items():
        prices = re.findall(rf"spend \$(\d+) on (?:\w+ )?{ad}\b|\$(\d+) on (?:\w+ )?{ad}\b", q["question"])
        if usd not in {float(x) for p in prices for x in p if x}:
            out.append(f"{ad} is booked at ${_f(usd)}, which is not one of its fixed options")
    return out


def shared_cap(q, got, truth, scopes, ad_limit, budget):
    caps = re.findall(r"shared cap published and effective on (\d{4}-\d\d-\d\d) (?:was|is) \$(\d+(?:\.\d+)?)", q["question"])
    caps = [c for c in caps if c[0] <= q["as_of"]]
    cov = re.search(r"shared cap covers ([^.]*?) together", q["question"])
    if not caps or not cov:
        return []
    ads, cap = set(re.findall(r"ad_\d+", cov.group(1))), float(max(caps)[1])
    used = sum(v for (ad, _), v in got.items() if ad in ads)
    out = [f"covered ads get ${_f(used)}, above the shared cap ${_f(cap)}"] if used > cap + 1e-6 else []
    total = sum(got.values())
    for k, t in truth.items():
        if not t["ok"]:
            continue
        here = sum(v for x, v in got.items() if x[1] == k[1])
        room = [budget - total, (ad_limit(k[1], k[0], q["as_of"]) or budget) - got.get(k, 0)]
        if scopes[k[1]]["max_spend_usd"] is not None:
            room.append(float(scopes[k[1]]["max_spend_usd"]) - here)
        if k[0] in ads:
            room.append(cap - used)
        if min(room) > 0.5:
            out.append(f"${min(room):.0f} more could go to {k[0]} in {k[1]} under the shared cap")
    return out


def figures(q, p, results, recompute):
    """Every percentage and cents amount in the prose must come from the recomputed records, the request or a cited note."""
    from itertools import combinations
    scopes = data.scopes(q["case_id"])
    notes = " ".join(l["reason"] for s in scopes for l in data.limits(s["scope_id"]) if l["effective_on"] <= q["as_of"])
    pct, usd = {float(q["secondary_limit_pct"])}, {float(q["budget_usd"]), float(p["unallocated_budget_usd"])}
    usd |= {float(a["allocation_usd"]) for a in p["allocations_json"]}  # "$65.00" is the $65 allocation
    for s in scopes:
        usd |= {float(x) for x in [s.get("max_spend_usd")] + [l["max_spend_usd"] for l in data.limits(s["scope_id"])] if x is not None}
    for r in results:
        if r["rate"] is not None:
            pct |= {r["rate"], 100 - r["rate"]}
        for x in (r["primary"], r["spend"], r["spend"] / r["outcomes"] if r["outcomes"] else None):
            if x is not None:
                usd.add(abs(x))
        if r["primary"] is not None and r["spend"]:  # value returned per dollar spent
            usd |= {abs(r["primary"]) / r["spend"], abs(r["primary"]) / r["spend"] + 1}
    for m in p["decision_metrics_json"]:
        pr = m.get("projection") or {}
        usd |= {abs(float(v)) for v in pr.values() if isinstance(v, (int, float))}
        if m["secondary"].get("basis"):
            pct |= {float(v) for v in m["secondary"].values() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    text = q["question"] + " " + notes
    for s in scopes:
        for d in data.deliveries(s["scope_id"]):
            for o in data.outcomes(d["delivery_id"]):
                if o["reported_on"] <= q["as_of"] and o["count"]:
                    usd.add((d["spend_usd"] or 0) / o["count"])
            for o in data.secondaries(d["delivery_id"]):
                if o["reported_on"] <= q["as_of"] and o["denominator"] and o["numerator"] is not None:
                    pct.add(100 * o["numerator"] / o["denominator"])
            usd.add(d["spend_usd"] or 0)
    for a, b in combinations(sorted(usd), 2):  # a stated gap between two costs
        usd = usd | {b - a} if len(usd) < 400 else usd
    for a, b in combinations(sorted(pct), 2):
        pct = pct | {b - a} if len(pct) < 400 else pct
    said = {float(x) for x in re.findall(r"(\d+(?:\.\d+)?) ?%", text)}
    said_usd = {float(x) for x in re.findall(r"\$(\d+(?:\.\d+)?)", text)}
    if "fixed booking options" in q["question"]:  # rates printed as "x of y" counts in the request
        n = [int(x) for x in re.findall(r"\b\d+\b", q["question"])]
        pct |= {100 * a / b for a in n for b in n + [sum(p) for p in combinations(n, 2)] if b}
    for x in [x for s in scopes for d in data.deliveries(s["scope_id"]) for x in [recompute(q, d["ad_id"], [d])]]:
        if x["primary"] is not None and x["spend"]:
            usd.add(abs(x["primary"]) / x["spend"])
    out = []
    prose = [p["rationale"] or ""] + [c.get("finding", "") for c in p["comparisons_json"]] + \
        [r.get("proposed_change") or "" for r in p["creative_recommendations_json"]]
    pairs = re.findall(r"(\d+) [^.;$%]{0,40}?(?:out of|of) (\d+)", " ".join(prose))
    pct |= {100 * (int(a) + d) / int(b) for a, b in pairs if int(b) for d in (-1, 0, 1)}  # "47 of 50", "one fewer"
    base = [r["outcomes"] for r in results if r["outcomes"]]
    pct |= {100 * abs(a - b) / b for a in base for b in base if a != b}  # "a 50% lift"
    briefs = " ".join(b.read_text(encoding="utf-8") for b in (data.DATA / "campaign_briefs").glob("*.md") if q["campaign_id"] in b.read_text(encoding="utf-8"))
    named = {d["ad_id"] for s in scopes for d in data.deliveries(s["scope_id"])} | \
        {d["ad_id"] for x in re.findall(r"delivery_\d+", q["question"]) for d in data.table("delivery_report") if d["delivery_id"] == x}
    ads = " ".join(known_text(a["ad_id"]) for a in data.table("ads") if a["ad_id"] in named or a["campaign_id"] == q["campaign_id"])
    extra = {float(x) for x in re.findall(r"(\d+(?:\.\d+)?) ?%", briefs + ads)}
    extra_usd = {float(x) for x in re.findall(r"\$(\d+(?:\.\d+)?)", briefs + ads)}
    for t in prose:
        t = t.replace(",", "")
        for x in re.findall(r"(?<![\d.])(\d+(?:\.\d+)?) ?%", t):
            dp = len(x.split(".")[1]) if "." in x else 0
            if not any(abs(v - float(x)) <= 0.5 * 10 ** -dp + 1e-6 for v in pct | said | extra):
                out.append(f"{x}% is not in the records, the request or a cited note")
        for x in re.findall(r"\$(\d+\.\d+)", t):
            dp = len(x.split(".")[1])
            if not any(abs(v - float(x)) <= 0.5 * 10 ** -dp + 1e-6 for v in usd | said_usd | extra_usd):
                out.append(f"${x} is not in the records, the request or a cited note")
    return out


def limit_claims(q, rationale):
    """"9.4% ... misses the 10% limit" must agree with the arithmetic."""
    out, lim, le = [], float(q["secondary_limit_pct"]), q["secondary_operator"] == "<="
    for s in re.split(r"(?<=[.;!?])\s+|;|,? (?:while|whereas|but) ", rationale or ""):
        # the limit itself ("the client's 8% cap") is not a measured rate; a measured 8.0% is
        rates = [float(m.group(1)) for m in re.finditer(r"(\d+(?:\.\d+)?) ?%", s)
                 if not (abs(float(m.group(1)) - lim) < 1e-9 and (re.match(r"\s*(?:\w+\s+){0,4}?(?:limit|cap|ceiling|floor|maximum|minimum|threshold|requirement)", s[m.end():], re.I)
                                                                or re.search(r"(?:the|its|a|an|client's|client’s|<=|>=|or)\s*$", s[:m.start()], re.I)))]
        if not rates or len(set(re.findall(r"ad_\d+", s, re.I))) > 1 or re.search(r"worst|best case|pending|unresolved|could|would", s, re.I):
            continue
        side = {x <= lim if le else x >= lim for x in rates}
        if len(side) != 1:
            continue
        good = side.pop()
        near_limit = r"(?:[^.;]|\.(?=\d)){0,40}(?:limit|ceiling|floor|cap|%)"
        bad_word = re.search(r"\b(miss(?:es|ed)?|fail(?:s|ed)(?= (?:the|its|this|that|our|at)\b)|breach\w*|" + ("exceeds?|exceeded|above|over" if le else "below|under") + r")\b" + near_limit, s, re.I)
        good_word = re.search(r"\b(within|meets|inside|passes|" + ("below|under" if le else "above|over|exceeds?") + r")\b" + near_limit, s, re.I)
        if good and bad_word and not good_word:
            out.append(f"says {rates[0]}% misses the {_f(lim)}% limit, but it meets it")
        if not good and good_word and not bad_word and not re.search(r"\bnot\b|n't", s):
            out.append(f"says {rates[0]}% meets the {_f(lim)}% limit, but it does not")
    return out


def known_text(ad_id):
    a = next((x for x in data.table("ads") if x["ad_id"] == ad_id), None)
    if not a:
        return ""
    media = [m for m in (a.get("media_path") or "").split(";") if m]
    notes = [json.dumps(v, ensure_ascii=False) for k, v in CATALOG.items() if any(k in m or m in k for m in media) or k == ad_id]
    return " ".join([a["ad_copy"] or "", a["cta"] or "", *notes])


def creative(q, p):
    out = []
    proposed = [c for c in p["comparisons_json"] if c["status"] == "proposed"]
    recs = p["creative_recommendations_json"]
    if not recs and re.search(r"Suggest one idea|suggest[^.]{0,40}creative", q["question"], re.I):
        out.append("the request asks for a creative idea, but none is recommended")
    elif proposed and not recs:
        out.append("a test is proposed without the creative recommendation it tests")
    for r in recs:
        ad, ref = r.get("ad_variant_id"), r.get("reference") or ""
        known = known_text(ad)
        w = _words(ref)
        peer = json.dumps(CATALOG, ensure_ascii=False) if re.search(r"\bpeer\b", ref) else " ".join(known_text(d["ad_id"]) for x in re.findall(r"delivery_\d+", q["question"])
                        for d in data.table("delivery_report") if d["delivery_id"] == x)
        notes = " ".join(l["reason"] for s in data.scopes(q["case_id"]) for l in data.limits(s["scope_id"]))
        if known and w and len(w & _words(known + peer + notes + q["question"])) < 0.4 * len(w):
            out.append(f"creative reference is not in {ad}'s copy, media notes or placement note")
        ends = [s["segment_end_ms"] for s in data.table("video_segment_metrics") for d in data.table("delivery_report")
                if d["delivery_id"] == s["delivery_id"] and d["ad_id"] == ad]
        scenes = [float(x) for x in re.findall(r"\[(\d+(?:\.\d+)?), \d+(?:\.\d+)?, ", known)] + \
                 [float(x) for x in re.findall(r"\[\d+(?:\.\d+)?, (\d+(?:\.\d+)?), ", known)]
        stop = max([e / 1000 for e in ends] + scenes, default=None)
        for mm, ss in re.findall(r"(\d\d):(\d\d)", ref):
            if stop is not None and int(mm) * 60 + int(ss) > stop + 1:
                out.append(f"creative timestamp {mm}:{ss} is past the end of {ad} ({stop:.0f}s)")
    return out


def design(q, c):
    """A proposed test must be runnable: two different arms, a decision rule on this client's metrics, real controls."""
    out = []
    norm = [re.sub(r"\W+", " ", re.sub(r"^[AB]: ?", "", a)).strip().lower() for a in c.get("arms", [])]
    if len(set(norm)) < len(norm):
        out.append("the test's arms are identical")
    rule = (c.get("decision_rule") or "").lower()
    event = _words(q["success_event"].replace("_", " ")) | {"outcome", "outcomes", "cost", "primary"}
    stems = {w[:4] for w in event | {"contribution", "value"}}
    if not any(w[:4] in stems for w in re.findall(r"[a-z0-9]{4,}", rule)):
        out.append("the decision rule does not use the client's outcome")
    if _f(q["secondary_limit_pct"]) not in rule and not _words(q["secondary_metric"].replace("_", " ")) & _words(rule):
        out.append("the decision rule ignores the secondary limit")
    held = [h for h in c.get("held_fixed") or [] if h.strip()]
    places = "|".join(re.escape(s["region"]) for s in data.scopes(q["case_id"]) if s["region"]) or "placement"
    if len(held) < 3 or not re.search(rf"audience|placement|market|geograph|random|population|booking|{places}", " ".join(held), re.I):
        out.append("held_fixed does not name the placement or audience and the other controls")
    if c.get("start_date"):
        out += slot(q, c)
    return out


def slot(q, c):
    """Dates and sample sizes against the signed quote, parsed here separately from the engine."""
    out = []
    note = next((l for l in data.table("ad_limits") if l["limit_id"] == c.get("source_id")), None)
    if note is None:
        return ["the test slot cites no signed quote"]
    t = note["reason"]
    part = re.search(rf"{c.get('slot')} costs [^.]*(?:\.\d+[^.]*)*\.", t, re.I)
    part = part.group(0) if part else t
    need = re.search(r"(?:must book|takes|needs) (\d+)", part)
    rate = re.search(r"(?:and (\d+) assigned per arm per day|assign (\d+) per arm each day|deliver(?:s)? (\d+) per arm per day)", part)
    if need and rate:
        need, rate = int(need.group(1)), int(next(x for x in rate.groups() if x))
        days = -(-need // rate)
        if c.get("sample_size_per_arm") != need:
            out.append(f"sample size per arm should be {need} from the signed quote")
        if c.get("delivery_days") != days:
            out.append(f"delivery should take {days} day(s) at {rate} per arm per day")
    iso = re.search(r"\d{4}-\d\d-\d\d", t)
    named = re.search(rf"(?:is|Start) ({'|'.join(MONTH)}) (\d+)", t)
    year = int(c["start_date"][:4])
    start = iso.group(0) if iso else dt.date(year, MONTH[named.group(1)], int(named.group(2))).isoformat() if named else None
    if start and c["start_date"] != start:
        out.append(f"the test should start {start}")
    if re.search(r"two (?:more )?days", t) and c.get("review_days") != 2:
        out.append("the signed quote allows two review days")
    due = re.search(rf"\b({'|'.join(MONTH)}) (\d+)\b", q["question"])
    if due and c.get("result_needed_by"):
        want = dt.date(year, MONTH[due.group(1)], int(due.group(2))).isoformat()
        if c["result_needed_by"] != want:
            out.append(f"the request needs the result by {want}")
    return out


def completed(q, c, recompute):
    if "arm_results" not in c:
        return []
    out, rows = [], [t for t in data.table("ab_tests") if t["comparison_id"] == c["comparison_id"]]
    deliveries = {d["delivery_id"]: d for d in data.table("delivery_report")}
    finding = c["finding"].replace(",", "")
    used = {d for r in c.get("arm_results", []) for d in r["delivery_ids"]}
    left = {t["delivery_id"] for t in rows} - used
    if set(c.get("excluded_deliveries") or []) != left:
        out.append(f"{c['comparison_id']}: excluded deliveries should be {sorted(left)}")
    for d in left:
        if d not in finding:
            out.append(f"{c['comparison_id']}: the finding does not explain leaving out {d}")
    audit = " ".join((rows[0]["assignment_method"] or "").split()) if rows else ""
    if audit and c.get("assignment_audit") != audit:
        out.append(f"{c['comparison_id']}: the assignment audit is missing or altered")
    arms = []
    for r in c.get("arm_results", []):
        t = recompute(q, r["ad_variant_id"], [deliveries[d] for d in r["delivery_ids"] if d in deliveries])
        arms.append(t)
        have = r["primary"]["value"]
        if (have is None) != (t["primary"] is None) or (have is not None and abs(have - t["primary"]) > 0.011):
            out.append(f"{c['comparison_id']} {r['arm_id']}: primary result does not recompute")
        seg = finding.split(f"{r['arm_id']} (", 1)[-1][:260]
        said = re.search(r"(\d+(?:\.\d+)?|pending) qualifying outcomes", seg)
        want = "pending" if t["outcomes"] is None else _f(t["outcomes"])
        if not said or (said.group(1) if said.group(1) == "pending" else _f(said.group(1))) != want:
            out.append(f"{c['comparison_id']} {r['arm_id']}: the finding should state {want} qualifying outcomes")
    if re.search(r"\bproves?\b|everywhere|guarantee|in all markets", re.sub(r"(?:not|n't|cannot|never) (?:\w+ )?prove\w*", "", c["finding"]), re.I):
        out.append(f"{c['comparison_id']}: the conclusion claims more than one test can support")
    return out


def primary_noise(q, c, recompute):
    """Equal-spend arms whose outcome counts differ by less than chance would explain (two Poisson counts)."""
    deliveries = {d["delivery_id"]: d for d in data.table("delivery_report")}
    a = [recompute(q, r["ad_variant_id"], [deliveries[d] for d in r["delivery_ids"]]) for r in c.get("arm_results", [])]
    if len(a) != 2 or any(x["outcomes"] is None or not x["spend"] for x in a) or not sum(x["outcomes"] for x in a):
        return None
    n, share = a[0]["outcomes"] + a[1]["outcomes"], a[0]["spend"] / (a[0]["spend"] + a[1]["spend"])
    z = abs(a[0]["outcomes"] - n * share) / (n * share * (1 - share)) ** 0.5
    return z


def citations(q, p, cells, got, truth):
    """Notes must describe their own source, and the records behind the decision must be cited, rivals included."""
    out, refs = [], {r["source_id"]: r.get("detail") or "" for r in p["evidence_refs_json"]}
    reports = {r["report_id"]: r["delivery_id"] for n in ("outcome_reports", "secondary_reports") for r in data.table(n)}
    deliveries = {d["delivery_id"]: d for d in data.table("delivery_report")}
    limits = {l["limit_id"]: l for l in data.table("ad_limits")}
    for sid, note in refs.items():
        d = deliveries.get(reports.get(sid, sid))
        ad = d["ad_id"] if d else limits[sid]["ad_id"] if sid in limits else None
        if ad and not re.search(rf"\b{ad}\b", note) and note != "A/B arm report":
            out.append(f"the note on {sid} does not describe it ({ad})")
            break
        if not note.strip():
            out.append(f"{sid} is cited without a note")
            break
    for k, t in truth.items():
        if not t["reports"] <= set(refs):
            out.append(f"the reports for {k[0]} in {k[1]}, part of the comparison, are not cited")
            break
    for ad, sid in truth:
        rows = [l for l in data.limits(sid) if l["ad_id"] == ad and l["effective_on"] <= q["as_of"] and l["reported_on"] <= q["as_of"]]
        if rows and not any(l["limit_id"] in refs for l in rows):
            out.append(f"the spending limit on {ad} is not cited")
    out += [f"{c['comparison_id']} is used but not cited" for c in p["comparisons_json"]
            if c["status"] == "analyzed" and c["comparison_id"] not in refs]
    return out


def retrieval(q, p, trace):
    """What the agent opened, against what the request needed. Returns (failures, notes)."""
    steps = (trace or {}).get("steps") or []
    if not steps:
        return [], []
    tools = [s["tool"] for s in steps if not s.get("error")]
    seen = {(s.get("input") or {}).get("ad_variant_id") for s in steps if s["tool"] == "inspect_creative"}
    fails, notes = [], []
    if "query_performance" not in tools:
        fails.append("the agent decided without reading performance data")
    if any(c["status"] == "analyzed" for c in p["comparisons_json"]) and "get_completed_tests" not in tools:
        fails.append("the agent reported a completed test it never opened")
    for r in p["creative_recommendations_json"]:
        if r.get("ad_variant_id") not in seen:
            notes.append(f"{r.get('ad_variant_id')}'s creative was changed without the agent opening its media notes")
    return fails, notes


def cheaper_elsewhere(q, p, truth, recompute):
    """"Cheaper but not eligible" must be true: some ineligible delivery has to beat the funded ad."""
    text = p["rationale"] or ""
    if not re.search(r"(?:cheaper|lower-cost|better)[^.;]{0,60}(?:ineligible|not eligible|cannot be (?:bought|booked|used)|can't be|on paper)|"
                     r"ineligible[^.;]{0,40}cheaper", text, re.I) or q["objective"] != "cost_per_outcome":
        return []
    funded = [truth[(a["ad_variant_id"], a["scope"]["scope_id"])]["primary"] for a in p["allocations_json"]
              if (a["ad_variant_id"], a["scope"]["scope_id"]) in truth]
    other = [recompute(q, d["ad_id"], [d])["primary"] for s in data.scopes(q["case_id"]) if str(s["eligible"]) != "1"
             for d in data.deliveries(s["scope_id"]) if d["delivery_date"] <= q["as_of"]]
    other = [x for x in other if x is not None]
    if funded and None not in funded and not any(x < max(funded) for x in other):
        return ["says a cheaper result exists in an ineligible placement, but none beats the funded ad"]
    return []


def served(q, p):
    """Any moment a recommendation or test cites must fall inside what viewers of that ad were actually served."""
    out = []
    for c in [c for c in p["comparisons_json"] if c["status"] == "proposed"]:
        ad = next(iter(re.findall(r"ad_\d+", c["arms"][0])), None) or (p["creative_recommendations_json"] or [{}])[0].get("ad_variant_id")
        sid = (c.get("scope") or {}).get("scope_id")
        win = [(s["segment_start_ms"] / 1000, s["segment_end_ms"] / 1000) for d in data.deliveries(sid) if d["ad_id"] == ad
               and d["delivery_date"] <= q["as_of"] for s in data.segments(d["delivery_id"])]
        text = " ".join(c["arms"] + c["varied"])
        for a, b in re.findall(r"(\d\d:\d\d)(?:\.\d+)? ?[–-] ?(\d\d:\d\d)", text):
            a, b = (int(x[:2]) * 60 + int(x[3:]) for x in (a, b))
            if re.search(rf"{a // 60:02d}:{a % 60:02d}", known_text(ad)):  # a clock time printed in the creative itself
                continue
            if a >= 60 or b >= 60 and b > 60 + max([e for _, e in win], default=60):
                out.append(f"the test cites {a // 60:02d}:{a % 60:02d}, which is not a moment in this video")
                break
    return out


def _sentences(text):
    return [s for s in re.split(r"(?<=[.;!?])\s+(?=[A-Z“\"a])|;\s*", (text or "").replace(",", "")) if s]


def counts(q, p, truth, recompute):
    """Whole numbers next to an outcome word must be a count in the records, the request or a note."""
    pool = set()
    for s in data.scopes(q["case_id"]):
        for d in data.deliveries(s["scope_id"]):
            pool |= {d.get(k) for k in ("impressions", "clicks", "spend_usd")}
            for o in data.outcomes(d["delivery_id"]):
                pool.add(o["count"])
            for o in data.secondaries(d["delivery_id"]):
                pool |= {o["numerator"], o["denominator"], (o["denominator"] or 0) - (o["numerator"] or 0)}
        for l in data.limits(s["scope_id"]):
            pool |= {float(x) for x in re.findall(r"\d+(?:\.\d+)?", l["reason"])}
    for t in truth.values():
        pool.add(t["outcomes"])
    for c in p["comparisons_json"]:
        for r in c.get("arm_results", []):
            pool.add(r["qualifying_outcomes"])
    for m in p["decision_metrics_json"]:
        pool |= {v for v in (m.get("projection") or {}).values() if isinstance(v, (int, float))}
    pool = {float(x) for x in pool if x is not None}
    pool |= {float(x) for x in re.findall(r"\d+(?:\.\d+)?", q["question"])}
    base = [t["outcomes"] for t in truth.values() if t["outcomes"]]
    pool |= {abs(a - b) for a in base for b in base} | {a + b for a in base for b in base}
    event = [w[:5] for w in _words(q["success_event"].replace("_", " "))] + ["outco", "order", "claim", "demo", "downl", "open", "purch", "verif",
                                                                           "confi", "reque", "result", "credi", "final", "paid", "kept", "retai"]
    out = []
    if "fixed booking options" in q["question"]:
        return out  # planned counts are sums across the request's options
    for s in _sentences(re.sub(r"\b([A-Z][a-z]{2})\. (\d+)", r"\1-\2", p["rationale"] or "")):
        s = re.sub(r"\b(?:ad|delivery|scope)_\d+|\d{4}-\d\d-\d\d|\d\d?:\d\d(?:\.\d+)?|“[^”]*”", " ", s)
        for m in re.finditer(r"(?<![\d.$:/-])(\d+)(?![\d.%:/-]) (\w+)", s):
            if any(m.group(2).lower().startswith(e) for e in event) and float(m.group(1)) not in pool and int(m.group(1)) > 2:
                out.append(f"{m.group(1)} {m.group(2)} is not a count in the records")
    return out


def own_figures(q, p, truth, recompute):
    """A rate, cost or count stated in a clause about one ad must be one of that ad's own figures."""
    mine, rival = {}, {}
    for s in data.scopes(q["case_id"]):
        by = {}
        for d in data.deliveries(s["scope_id"]):
            by.setdefault(d["ad_id"], []).append(d)
        for ad, ds in by.items():
            for group in [ds] + [[d] for d in ds]:
                t = recompute(q, ad, group)
                for v in (t["rate"], t["primary"], t["spend"], t["spend"] / t["outcomes"] if t["outcomes"] else None, t["outcomes"],
                          abs(t["primary"]) / t["spend"] if t["primary"] is not None and t["spend"] else None):
                    if v is not None:
                        mine.setdefault(ad, set()).add(abs(v))
    text = re.sub(r"(?<=\d),(?=\d{3})", "", p["rationale"] or "")
    text = re.sub(r"“[^”]*”", " ", text)
    out, names = [], list(re.finditer(r"\bad_\d+\b", text, re.I))
    for i, m in enumerate(names):
        end = names[i + 1].start() if i + 1 < len(names) else len(text)
        # Only the plain form "ad_X has / costs / is at ... 4.75": comparisons and "its" can point back to another ad.
        if re.search(r"\b(?:versus|vs\.?|than|beats?|beat|over|against|use|not fund|compared (?:with|to))\s+(?:\w+\s+)?$", text[:m.start()], re.I):
            continue
        clause = re.split(r"[.;](?=\s|$)|[,(:—]|\b(?:versus|vs|while|but|than|against|compared|and|both|whereas|although|beats?|its|floor)\b", text[m.end():end])[0]
        ad = m.group(0).lower()
        amounts = {float(a["allocation_usd"]) for a in p["allocations_json"]} | {float(q["budget_usd"])}
        for x in re.findall(r"(?<![\d.])(\d+\.\d+)", clause):
            if float(x) in amounts:  # "$140.00" is an amount, not a metric
                continue
            dp = len(x.split(".")[1])
            fits = lambda vals: any(abs(v - float(x)) <= 0.5 * 10 ** -dp + 1e-6 for v in vals)
            others = {a for a, v in mine.items() if a != ad and fits(v)}
            if others and ad in mine and not fits(mine[ad]):
                out.append(f"gives {ad} the figure {x}, which belongs to {sorted(others)[0]}")
    return out


def status_claims(q, p, truth):
    """Plain statements about eligibility and settlement must match the records."""
    out, scopes = [], data.scopes(q["case_id"])
    regions = {}
    for s in scopes:
        regions.setdefault(s["region"], set()).add(str(s["eligible"]) == "1")
    for s in _sentences(p["rationale"]):
        for r, flags in regions.items():
            if not r or r.lower() not in s.lower():
                continue
            if flags == {True} and re.search(rf"(?<!in )(?<!in the )\b{re.escape(r)}\b (?:\w+ )?(?:is|was) (?:not eligible|ineligible)(?! for this spend because)", s, re.I):
                out.append(f"says {r} is not eligible, but it is")
            if flags == {False} and re.search(rf"\b{re.escape(r)}\b (?:is|was) (?:eligible|approved)\b", s, re.I):
                out.append(f"says {r} is eligible, but it is not")
            if flags == {False} and re.search(rf"\b(?:repeat|run|roll out|apply|fund|book)\b[^.;]{{0,40}}\b(?:only )?in {re.escape(r)}\b(?! (?:once|after|when|if))", s, re.I) \
                    and not re.search(r"\bnot\b|n't|\bonce\b|\bafter\b|\bif\b|\bwhen\b|approval first|needs approval", s.split(r)[0], re.I):
                out.append(f"says to act in {r}, which is not eligible")
        ads = set(re.findall(r"ad_\d+", s))
        if len(ads) == 1:
            ad = ads.pop()
            t = [v for k, v in truth.items() if k[0] == ad]
            if t and all(v["outcomes"] is not None and v["rate"] is not None for v in t) and \
                    re.search(rf"{ad}\b(?:(?!\b(?:but|its|while|and)\b)[^.]){{0,60}}\b(?:is|are|remains?|still) (?:still )?(?:pending|unsettled)", s):
                out.append(f"says {ad} is pending, but its results are settled")
    return out


def paired_figures(q, p, recompute):
    """"76 reviews at $4.91 each": count and unit cost must come from the same delivery or pooled cell.
    "ad_X ... costlier at $6.22": the figure must be that ad's own."""
    pairs, mine = [], {}
    peers = [d for x in re.findall(r"delivery_\d+", q["question"]) for d in data.table("delivery_report") if d["delivery_id"] == x]
    cells = {}
    for d in [d for s in data.scopes(q["case_id"]) for d in data.deliveries(s["scope_id"])] + peers:
        cells.setdefault((d["ad_id"], d["scope_id"]), []).append(d)
    for (ad, _), ds in cells.items():
        for group in [ds] + [[d] for d in ds]:
            t = recompute(q, ad, group)
            seen = [t["outcomes"]] if t["outcomes"] else []
            spend = t["spend"]
            for d in group if len(group) == 1 else []:  # a superseded count may be quoted as such
                seen += [o["count"] for o in data.outcomes(d["delivery_id"]) if o["count"] and o["reported_on"] <= q["as_of"]]
            pairs += [(n, spend / n) for n in seen]
            mine.setdefault(ad, set()).update(spend / n for n in seen)
            if t["primary"] is not None:
                mine[ad].add(abs(t["primary"]))
                mine[ad].add(abs(t["primary"]) / spend if spend else 0)
                pairs.append((t["outcomes"], abs(t["primary"]) / spend if spend else 0))
    text = re.sub(r"(?<=\d),(?=\d{3})", "", p["rationale"] or "")
    text = re.sub(r"“[^”]*”", " ", text)
    near = lambda a, x: abs(a - float(x)) <= 0.0051
    out = []
    for n, x in re.findall(r"(?<![\w.$:–-])(\d+) (?!spend|more)(?:(?!\b(?:versus|vs|and \d|against|confirmed.outcome|confirmed outcomes|requirement)\b)[^$.;\d]){3,90}? at \$(\d+\.\d\d)(?= (?:each|per)\b|[,;.] ?|$)", text):
        if any(near(c, x) for _, c in pairs) and not any(a == float(n) and near(c, x) for a, c in pairs):
            out.append(f"states {n} outcomes at ${x}, but those come from different results")
    for m in re.finditer(r"\b(ad_\d+)\b((?:(?!\bad_\d+\b)[^.;])*?)\b(?:costlier|cheaper|costs?(?: more)?|higher|lower)\b(?:(?!than|\bad_)[^$.;]){0,30}\$(\d+\.\d\d)", text, re.I):
        ad, x = m.group(1).lower(), m.group(3)
        before = text[max(0, m.start() - 25):m.start()]
        if re.search(r"\b(?:versus|vs\.?|than|beats?|beat|over|against)\s+(?:\w+\s+)?$", before, re.I) or re.search(r"\$|\bits\b", m.group(2)):
            continue
        if ad in mine and not any(near(c, x) for c in mine[ad]) and any(near(c, x) for a, v in mine.items() if a != ad for c in v):
            out.append(f"gives {ad} the cost ${x}, which belongs to another ad")
    return out


# ---- Claims checked against the records by type (evidence scope, test logic, direction words) ----

def _case_deliveries(q):
    mine = {d["delivery_id"]: d for s in data.scopes(q["case_id"]) for d in data.deliveries(s["scope_id"])}
    named = set(re.findall(r"delivery_\d+", q["question"]))
    return mine, named


def evidence_scope(q, p, got):
    """Cited records must belong to this request (its scopes or a delivery the request names) and be visible at the cutoff."""
    out, mine, named = [], *_case_deliveries(q)
    ok_del = set(mine) | named
    scopes = {s["scope_id"] for s in data.scopes(q["case_id"])}
    reports = {r["report_id"]: r for n in ("outcome_reports", "secondary_reports") for r in data.table(n)}
    limits = {l["limit_id"]: l for l in data.table("ad_limits")}
    tests = {}
    for t in data.table("ab_tests"):
        tests.setdefault(t["comparison_id"], []).append(t)
    segs = {s["segment_report_id"]: s for s in data.table("video_segment_metrics")}
    deliveries = {d["delivery_id"]: d for d in data.table("delivery_report")}
    ids = [r["source_id"] for r in p["evidence_refs_json"]]
    for sid in ids:
        peer = lambda d: (next((a for a in data.table("ads") if a["ad_id"] == (deliveries.get(d) or {}).get("ad_id")), {}) or {}).get("ad_source") == "peer"
        if sid in reports and reports[sid]["delivery_id"] not in ok_del and not peer(reports[sid]["delivery_id"]):
            out.append(f"{sid} is another request's report")
        elif sid.startswith("delivery_") and sid not in ok_del and not peer(sid):
            out.append(f"{sid} is another request's delivery")
        elif sid.startswith("scope_") and sid not in scopes:
            out.append(f"{sid} is not a placement of this request")
        elif sid in limits and limits[sid]["scope_id"] not in scopes:
            out.append(f"{sid} is another request's limit")
        elif sid in tests:
            rows = tests[sid]
            if not any(r["delivery_id"] in ok_del for r in rows):
                out.append(f"{sid} is another request's test")
            elif min(r["reported_on"] for r in rows) > q["as_of"]:
                out.append(f"{sid} was reported after the cutoff")
        elif sid in segs and (segs[sid]["delivery_id"] not in ok_del or segs[sid]["reported_on"] > q["as_of"]):
            out.append(f"{sid} is not a segment report visible for this request")
    for ad, sid in got:
        if sid not in ids:
            out.append(f"the funded placement {sid} is not cited")
        if not any(d["ad_id"] == ad and d["scope_id"] == sid and d["delivery_id"] in ids for d in mine.values()):
            out.append(f"no delivery behind funded {ad} is cited")
    return out


UP = r"lower|lowers|cheaper|less|beats?|outperforms?|reduces?|falls?|improves?|more|higher|raises?|increases?|fewer|worse"


def rule_logic(q, c, rates=()):
    """The decision rule must move toward the client's objective and keep the request's limit and its direction."""
    out, rule = [], " ".join((c.get("decision_rule") or "").split())
    low = rule.lower()
    lim = float(q["secondary_limit_pct"])
    for x in re.findall(r"(\d+(?:\.\d+)?) ?%", rule):
        if abs(float(x) - lim) > 1e-9 and not any(abs(float(x) - v) < 0.0051 for v in rates if v is not None):
            out.append(f"the decision rule uses {x}%, but the limit is {_f(lim)}%")
    le = q["secondary_operator"] == "<="
    wrong = r"at or above|above|exceeds?|over|more than|>=" if le else r"at or below|below|under|less than|<="
    right = r"at or below|below|under|within|no more than|<=|meets?|passes|cap|limit" if le else r"at or above|above|over|at least|>=|meets?|passes|floor|limit"
    tail = re.search(rf"(?<![\d.]){_f(lim)} ?%|\b(?:limit|ceiling|floor|cap)\b", rule)
    clause = low[max(0, tail.start() - 40):tail.end() + 5] if tail else ""
    if clause and re.search(rf"\b(?:{wrong})\b", clause) and not re.search(rf"\b(?:{right.replace('|cap|limit', '')})\b", clause):
        out.append("the decision rule reverses the direction of the limit")
    if q["objective"] == "cost_per_outcome":
        bad = r"\b(?:raises|higher cost|more expensive|costs? more|increases? (?:the )?cost)\b|cost[^.;]{0,40}\b(?:rises|increases|goes up)\b"
        good = r"\b(?:lower|lowers|cheaper|less|beats?|outperforms?|reduces?|falls?|improves?|better)\b"
    else:
        bad = r"\bfewer\b|\b(?:lower|less) (?:net |confirmed |qualifying )?(?:value|outcomes|units|orders)\b"
        good = r"\b(?:more|higher|beats?|outperforms?|increases?|raises?|improves?|better)\b"
    if re.search(bad, low) or not re.search(good, low):
        out.append("the decision rule does not move toward the client's objective")
    return out


def arms_differ(c):
    """Arm B must change something real, not restate arm A; the change cannot also be listed as held fixed."""
    for h in c.get("held_fixed") or []:
        w = _words(h)
        norm = lambda t: re.sub(r"\W+", " ", t).strip().lower()
        if any(norm(h) == norm(v) or len(_words(v)) >= 3 and len(w & _words(v)) >= 0.8 * len(_words(v)) for v in c.get("varied") or []):
            return [f"held_fixed lists the varied change itself: {h[:60]}"]
    a, b = [re.sub(r"^[AB]: ?", "", x) for x in (c.get("arms") or ["", ""])[:2]]
    new = _words(b) - _words(a) - {"again", "also", "still", "same", "one", "change", "changed", "only", "edit", "version", "with"}
    return [] if new or not (a and b) else ["arm B adds nothing that arm A does not already have"]


def _quotes(t):
    return [x.strip(" .") for x in re.findall(r"“([^”]{12,})”", t or "")]


def test_logic(q, p, c, recompute):
    """A completed test: its stated change, winner, chance statements and credit must follow from the test records."""
    out = []
    rows = [t for t in data.table("ab_tests") if t["comparison_id"] == c["comparison_id"]]
    change = " ".join(r["changed_element"] or "" for r in rows)
    varied = " ".join(c.get("varied") or [])
    w = _words(varied)
    ELEM = {"cta": r"\bcta\b|button|call to action", "caption": r"caption|copy|line|sentence|wording|text", "image": r"image|photo|still|render|media|visual|thumbnail|cover",
            "opening": r"opening|first|intro", "color": r"colou?r", "language": r"language|translat|telugu|hindi|spanish", "price": r"price|offer|discount"}
    named = [k for k, pat in ELEM.items() if re.search(pat, varied, re.I)]
    if named and "presentation" not in change and not all(re.search(ELEM[k], change, re.I) for k in named):
        out.append(f"{c['comparison_id']}: 'varied' names a change the test record does not show")
    elif w and len(w & _words(change + " " + " ".join(r["held_fixed"] or "" for r in rows))) < 0.3 * len(w):
        out.append(f"{c['comparison_id']}: 'varied' does not describe the change in the test record")
    first = min((r["arm_id"] for r in rows), default=None)
    treat = " ".join(dict.fromkeys(r["changed_element"] or "" for r in rows if r["arm_id"] != first))
    n_changes = len(re.findall(r"changed from|\bAdded\b|\bReplaced\b|\bRemoved\b|attachment changed|language from", treat))
    finding = " ".join((c.get("finding") or "").split())
    if n_changes >= 2 or re.search(r"presentation|full ads?\b|package|bundle|media_path|different advertised", treat + varied, re.I):
        n_changes = max(n_changes, 2)
        for s in re.split(r"(?<=[.;])\s+", finding):
            if re.search(r"\balone\b|\bsingle (?:edit|element|change)\b|\b(?:caused|drove|explains?) the (?:gain|lift|improvement|win)", s, re.I) \
                    and not re.search(r"\b(?:not|cannot|can't|no|without|never|neither)\b|n't", s, re.I):
                out.append(f"{c['comparison_id']}: credits one element although the test changed {n_changes} things")
                break
    res = c.get("arm_results") or []
    deliveries = {d["delivery_id"]: d for d in data.table("delivery_report")}
    if len(res) == 2:
        t = {r["ad_variant_id"]: recompute(q, r["ad_variant_id"], [deliveries[d] for d in r["delivery_ids"] if d in deliveries]) for r in res}
        if all(v["primary"] is not None for v in t.values()) and len(t) == 2:
            (a, ta), (b, tb) = t.items()
            better = (lambda x, y: x < y) if q["objective"] == "cost_per_outcome" else (lambda x, y: x > y)
            win = a if better(ta["primary"], tb["primary"]) else b if better(tb["primary"], ta["primary"]) else None
            for m in re.finditer(r"\b(ad_\d+)\b(?:(?!\bad_\d+\b)[^.;]){0,40}?\b(?:beat|beats|outperformed|won|was cheaper|delivered more|produced more)\b"
                                 r"|(?<!not )\bsupports? (?:the )?(?:full |tested |edited )?(ad_\d+)\b(?! as (?:safe|the only))", finding):
                named = m.group(1) or m.group(2)
                if win and named in t and named != win and not re.search(r"\bnot\b|n't", m.group(0)):
                    out.append(f"{c['comparison_id']}: names {named} as the winner, but {win} did better")
                    break
        for m in re.finditer(r"\((\d+) of (\d+) versus (\d+) of (\d+)\) (is within noise|is larger than chance would explain)", finding):
            x1, n1, x2, n2 = map(int, m.groups()[:4])
            pool = (x1 + x2) / (n1 + n2)
            se = (pool * (1 - pool) * (1 / n1 + 1 / n2)) ** 0.5
            z = abs(x1 / n1 - x2 / n2) / se if se else 0
            if (z < 1.96) != m.group(5).startswith("is within"):
                out.append(f"{c['comparison_id']}: says the rate difference {m.group(5)[3:]}, but z={z:.1f}")
        z = primary_noise(q, c, recompute)
        if z is not None and z < 1.96 and re.search(r"(?:outcome|order|primary)[^.;]{0,40}larger than chance|significant(?:ly)? (?:more|fewer|better)", finding, re.I):
            out.append(f"{c['comparison_id']}: calls the outcome difference beyond chance, but z={z:.1f}")
    return out


def repeats_completed(q, p, c, recompute):
    """A proposed test must not rerun an edit that a clean completed test already settled."""
    out = []
    arm_a = (c.get("arms") or [""])[0]
    arm_b = " ".join((c.get("arms") or ["", ""])[1:]) + " " + " ".join(c.get("varied") or [])
    for d in [d for d in p["comparisons_json"] if d["status"] == "analyzed" and d.get("arm_results")]:
        rows = [t for t in data.table("ab_tests") if t["comparison_id"] == d["comparison_id"]]
        first = min((r["arm_id"] for r in rows), default=None)
        treat = " ".join(r["changed_element"] or "" for r in rows if r["arm_id"] != first)
        added = [x for x in _quotes(treat) if x not in " ".join(r["changed_element"] or "" for r in rows if r["arm_id"] == first)]
        clean = not d.get("excluded_deliveries") and all(r["secondary"].get("meets_limit") and r["primary"]["value"] is not None for r in d["arm_results"])
        if clean and any(x[:40] in arm_b and x[:40] not in arm_a for x in added):
            out.append(f"the proposed test repeats the edit that {d['comparison_id']} already tested cleanly")
    return out


def quoted_fields(q, c, quoted):
    """When a signed quote prices the test, the plan must give its cost and timing."""
    if quoted and c.get("status") == "proposed" and not all(k in c for k in ("estimated_cost_usd", "fits_budget")):
        return ["a signed quote prices this test, but the plan gives no cost"]
    return []


def units(q, p):
    want = "count" if q["objective"] == "max_confirmed_outcomes" else "USD"
    return [f"{m['ad_variant_id']}: primary unit should be {want}" for m in p["decision_metrics_json"] if m["primary"].get("unit") != want][:1]


def direction_words(q, p, truth):
    """"ad_X is cheaper / more expensive than ad_Y" must match the recomputed costs; the funded market must be the one named."""
    out, text = [], " ".join((p["rationale"] or "").split())
    cost = {}
    for (ad, sid), t in truth.items():
        if t["primary"] is not None:
            cost.setdefault(ad, set()).add(t["primary"])
    sents = re.split(r"(?<=[.;!?])\s+", text)
    last = None
    for s in sents:
        if q["objective"] == "cost_per_outcome":
            for m in re.finditer(r"\b(cheaper|lower[- ]cost|less expensive|more expensive|costlier|higher[- ]cost)\b(?:[^.;$]{0,20}?) (?:than|versus|vs\.?) (ad_\d+)", s):
                before = re.findall(r"\bad_\d+\b", s[:m.start()]) or ([last] if re.match(r"(?:It|Its|This|That)\b", s) and last else [])
                if not before:
                    continue
                a, b = before[-1], m.group(2)
                if a in cost and b in cost and len(cost[a]) == 1 and len(cost[b]) == 1 and a != b:
                    x, y = next(iter(cost[a])), next(iter(cost[b]))
                    says_cheaper = m.group(1).startswith(("cheaper", "lower", "less"))
                    if abs(x - y) > 0.005 and says_cheaper != (x < y) and not re.search(r"\bnot\b|n't|\balthough\b|\beven though\b", s[:m.start()]):
                        out.append(f"says {a} is {m.group(1)} than {b}, but the records show the opposite")
            m = re.search(r"\b(ad_\d+) (?:is|was|are) (?:also |still )?(cheaper|more expensive|costlier)\b(?! than)", s)
            others = [x for x in dict.fromkeys(re.findall(r"\bad_\d+\b", s)) if m and x != m.group(1)]
            if m and len(others) == 1 and m.group(1) in cost and others[0] in cost and len(cost[m.group(1)]) == 1 == len(cost[others[0]]):
                x, y = next(iter(cost[m.group(1)])), next(iter(cost[others[0]]))
                if abs(x - y) > 0.005 and (m.group(2) == "cheaper") != (x < y) and not re.search(r"\bnot (?:cheaper|more)|although|even though", s):
                    out.append(f"says {m.group(1)} is {m.group(2)} than {others[0]}, but the records show the opposite")
        ads = re.findall(r"\bad_\d+\b", s)
        last = ads[-1] if ads else last
    regions = {s["scope_id"]: s["region"] for s in data.scopes(q["case_id"]) if s["region"]}
    names = set(regions.values())
    for a in p["allocations_json"]:
        ad, sid = a["ad_variant_id"], a["scope"]["scope_id"]
        home = regions.get(sid)
        if not home or len(names) < 2:
            continue
        amt = f"${_f(a['allocation_usd'])}"
        for s in sents:
            if ad in s and amt in s.replace(",", "") and re.search(r"\b(?:fund|put|spend|book|commit|gets?|give|move|allocate)\b", s, re.I) \
                    and not re.search(r"\bnot\b|n't|ineligible|approval", s):
                said = {n for n in names if re.search(rf"\b{re.escape(n)}\b", s)}
                if said and home not in said:
                    out.append(f"says {ad}'s ${_f(a['allocation_usd'])} goes to {sorted(said)[0]}, but it is funded in {home}")
                    break
    return out


def requirement_evidence(q, p):
    """The evidence for a creative verdict must describe this ad's media, copy or a reviewed note."""
    out = []
    for m in p["decision_metrics_json"]:
        cr = m.get("creative_requirement")
        if not cr or not cr.get("evidence"):
            continue
        w = _words(cr["evidence"])
        known = _words(known_text(m["ad_variant_id"]) + " " + " ".join(l["reason"] for l in data.limits(m["scope"]["scope_id"])) + q["question"])
        if w and len(w & known) < 0.3 * len(w):
            out.append(f"{m['ad_variant_id']}: the creative-check evidence does not describe this ad")
            break
    return out


def recommendation_fits_test(p):
    """The recommended creative change should be what the proposed test varies."""
    prop = [c for c in p["comparisons_json"] if c["status"] == "proposed"]
    out = []
    for r in p["creative_recommendations_json"]:
        w = _words(r.get("proposed_change"))
        if prop and w and not w & _words(" ".join(prop[0].get("arms", []) + prop[0].get("varied", []))):
            out.append(f"the creative change for {r.get('ad_variant_id')} is not what the proposed test varies")
    return out


def settled_claims(q, p, truth, recompute):
    """A result the plan calls confirmed must be settled in the records at the cutoff."""
    deliveries = {d["delivery_id"]: d for d in data.table("delivery_report")}
    pending = {ad for (ad, _), t in truth.items() if t["rate"] is None or t["outcomes"] is None}
    settled = {ad for (ad, _), t in truth.items() if t["rate"] is not None and t["outcomes"] is not None}
    treat = None
    for c in p["comparisons_json"]:
        for r in c.get("arm_results") or []:
            t = recompute(q, r["ad_variant_id"], [deliveries[d] for d in r["delivery_ids"] if d in deliveries])
            (pending if t["rate"] is None or t["outcomes"] is None else settled).add(r["ad_variant_id"])
            treat = r["ad_variant_id"]
    pending -= settled
    out, last = [], None
    texts = [p["rationale"] or ""] + [c.get("finding") or "" for c in p["comparisons_json"]]
    for text in texts:
        for clause in re.split(r"(?<=[.;!?])\s+|,? but |,? while |; ", " ".join(text.split())):
            ads = [a.lower() for a in re.findall(r"\bad_\d+\b", clause, re.I)]
            subj = ads[:1] or ([treat] if re.search(r"\b(?:edited|treatment|new) (?:ad|arm|version|copy)\b", clause, re.I) else []) \
                or ([last] if re.match(r"(?:its|it|this|that)\b", clause, re.I) and last else [])
            if subj and subj[0] in pending and re.search(r"\b(?:is|are|was|were) (?:now |still )?confirmed\b|\bconfirmed at\b|\bstill confirmed\b", clause) \
                    and not re.search(r"\bnot (?:yet )?(?:been )?confirmed|n't (?:been |yet )?confirmed|\bpending\b|\bonce\b|\buntil\b|\bif\b|\bwhen\b", clause, re.I):
                out.append(f"calls {subj[0]}'s result confirmed, but it is still pending at the cutoff")
                return out
            if ads:
                last = ads[-1]
            elif re.search(r"\b(?:edited|treatment) (?:ad|arm)\b", clause, re.I) and treat:
                last = treat
    return out


def foreign_rows(q, p, recompute):
    """Metric rows for placements outside the eligible set must still recompute from their own records."""
    out = []
    scopes = {s["scope_id"]: s for s in data.scopes(q["case_id"])}
    for m in p["decision_metrics_json"]:
        sid = m["scope"]["scope_id"]
        if sid not in scopes:
            out.append(f"metric row for {sid}, which is not a placement of this request")
            continue
        if str(scopes[sid]["eligible"]) == "1":
            continue
        ds = [d for d in data.deliveries(sid) if d["ad_id"] == m["ad_variant_id"] and d["delivery_date"] <= q["as_of"]]
        t = recompute(q, m["ad_variant_id"], ds)
        v = m["primary"]["value"]
        if (v is None) != (t["primary"] is None) or (v is not None and abs(v - t["primary"]) > 0.011 and not m.get("projection")):
            out.append(f"{m['ad_variant_id']} in {sid}: primary metric does not recompute")
            break
    return out


def note_matches(q, p):
    """Each evidence note must say something about its own source: its ad, market, metric, a number in it, or its kind."""
    reports = {r["report_id"]: r for n in ("outcome_reports", "secondary_reports") for r in data.table(n)}
    deliveries = {d["delivery_id"]: d for d in data.table("delivery_report")}
    limits = {l["limit_id"]: l for l in data.table("ad_limits")}
    scopes = {s["scope_id"]: s for s in data.table("case_scopes")}
    kind = r"report|limit|cap|delivery|deliver|spend|spent|test|arm|brief|request|budget|segment|scope|placement|market|ad\b|copy|cta|media|creative|outcome|rate|order|install|peer|flight|offer|audience|window|support|evidence|source|plan|record|data"
    for ref in p["evidence_refs_json"]:
        sid, note = ref["source_id"], (ref.get("detail") or "")
        rec = reports.get(sid) or deliveries.get(sid) or limits.get(sid) or scopes.get(sid)
        if not rec or not note.strip():
            continue
        d = deliveries.get(rec.get("delivery_id")) or rec
        sc = scopes.get(d.get("scope_id")) or {}
        vocab = _words(" ".join(str(v) for v in list(rec.values()) + [d.get("ad_id"), sc.get("region"), q["success_event"],
                                                                     q["secondary_metric"]] if v is not None).replace("_", " "))
        if not (_words(note) & vocab) and not re.search(kind, note, re.I):
            return [f"the note on {sid} does not describe that record"]
    return []


def wrong_ad_notes(q, p):
    """A note that names an ad must name the ad of the record it describes."""
    reports = {r["report_id"]: r["delivery_id"] for n in ("outcome_reports", "secondary_reports") for r in data.table(n)}
    deliveries = {d["delivery_id"]: d["ad_id"] for d in data.table("delivery_report")}
    limits = {l["limit_id"]: l["ad_id"] for l in data.table("ad_limits")}
    for ref in p["evidence_refs_json"]:
        sid = ref["source_id"]
        ad = deliveries.get(reports.get(sid, sid)) or limits.get(sid)
        named = {x.lower() for x in re.findall(r"\bad_\d+\b", ref.get("detail") or "", re.I)}
        if ad and named and ad not in named:
            return [f"the note on {sid} names {sorted(named)[0]}, but the record is {ad}'s"]
    return []


def budget_claims(q, p):
    """"The full budget is allocated" must be true."""
    left = float(p["unallocated_budget_usd"] or 0)
    if left > 0.5 and re.search(r"\b(?:full|entire|whole|all of the|the) budget is (?:fully )?(?:allocated|spent|used|committed)|nothing (?:is )?left unallocated|no budget (?:is )?left",
                                p["rationale"] or "", re.I):
        return [f"says the whole budget is used, but ${_f(left)} is unallocated"]
    return []


def superseded_citations(q, p):
    """A cited report must be the latest one visible for its delivery and measure, unless a newer one is cited too."""
    rows = {}
    for n in ("outcome_reports", "secondary_reports"):
        for r in data.table(n):
            rows[r["report_id"]] = r
    ids = {r["source_id"] for r in p["evidence_refs_json"]}
    notes = {r["source_id"]: (r.get("detail") or "") for r in p["evidence_refs_json"]}
    for sid in ids:
        r = rows.get(sid)
        if not r or r["reported_on"] > q["as_of"]:
            continue
        kind = ("event", r["event"]) if "event" in r else ("metric", r.get("metric"))
        newer = [x for x in rows.values() if x["delivery_id"] == r["delivery_id"] and x.get(kind[0]) == kind[1]
                 and r["reported_on"] < x["reported_on"] <= q["as_of"]
                 and not re.search(r"placeholder|operational dashboard", x.get("measurement_definition") or "", re.I)]
        if newer and not any(x["report_id"] in ids for x in newer) and \
                not re.search(r"supersed|earlier|preliminary|replaced|previous|initial|first", notes[sid], re.I):
            return [f"{sid} is superseded by {newer[0]['report_id']}, which is not cited"]
    return []

