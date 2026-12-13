"""Evaluator for the whole agent: evidence, reasoning and decision checks per case.

Independent of the engine's allocation code: it re-reads the dataset and re-derives every check.
On sample requests it also compares with the worked plans.
"""
import collections
import csv
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
import data  # noqa: E402
import record_checks as rc  # noqa: E402
from text_checks import funding_claims, coverage_gaps  # noqa: E402
from record_checks import _words  # noqa: E402

REPORTS = {r["report_id"]: r for n in ("outcome_reports", "secondary_reports") for r in data.table(n)}
LIMITS = {r["limit_id"]: r for r in data.table("ad_limits")}
DELIVS = {r["delivery_id"]: r for r in data.table("delivery_report")}
TESTS = {r["comparison_id"] for r in data.table("ab_tests")}
SEGS = {r["segment_report_id"]: r for r in data.table("video_segment_metrics")}
ADS = {r["ad_id"]: r for r in data.table("ads")}


DRAFTS = ("superseded", "preliminary", "provisional", "earlier", "initial", "first quote", "mock-up", "working draft",
          "unsigned", "assumed")
BRIEFS = {f"campaign_briefs/{b.name}" for b in (data.DATA / "campaign_briefs").glob("*.md")}
SPECIAL = re.compile(r"fixed booking options|full-budget alternatives|Book at most one complete block|shared cap covers")


def _latest(rows, as_of):
    rows = [r for r in rows if r["reported_on"] <= as_of
            and not re.search(r"placeholder|operational dashboard", r.get("measurement_definition") or "", re.I)]
    return max(rows, key=lambda r: (r["reported_on"], int(r["report_id"].split("_")[-1])), default=None)


def _open(r, value, as_of):
    return r[value] is None or bool(r["settles_on"] and r["settles_on"] > as_of) \
        or "still open" in (r.get("measurement_definition") or "")


def recompute(q, ad_id, deliveries):
    """Spend, settled outcomes and secondary rate straight from the records (None = not settled at the cutoff)."""
    spend, outs, num, den, settled, reports = 0.0, 0, 0, 0, True, set()
    for d in deliveries:
        spend += d["spend_usd"] or 0
        o = _latest([r for r in data.outcomes(d["delivery_id"]) if r["event"] == q["success_event"]], q["as_of"])
        s = _latest([r for r in data.secondaries(d["delivery_id"]) if r["metric"] == q["secondary_metric"]], q["as_of"])
        reports |= {r["report_id"] for r in (o, s) if r}
        outs = None if outs is None or o is None or _open(o, "count", q["as_of"]) else outs + o["count"]
        if s is None or _open(s, "numerator", q["as_of"]) or not s["denominator"]:
            settled = False
        else:
            num, den = num + s["numerator"], den + s["denominator"]
    rate = 100 * num / den if settled and den else None
    unit = re.search(rf"\$([\d.]+)(?: per qualifying unit)? for {ad_id}\b", q["question"])
    unit = float(unit.group(1)) if unit else float(q["outcome_value_usd"]) if q["outcome_value_usd"] else None
    if outs is None:
        primary = None
    elif q["objective"] == "max_confirmed_outcomes":
        primary = outs
    elif q["objective"] == "net_value":
        primary = outs * unit - spend if unit is not None else None
    else:
        primary = spend / outs if outs else None
    return {"spend": spend, "outcomes": outs, "primary": primary, "rate": rate, "reports": reports}


def ad_limit(scope_id, ad_id, as_of):
    rows = [l for l in data.limits(scope_id) if l["ad_id"] == ad_id and l["effective_on"] <= as_of and l["reported_on"] <= as_of]
    firm = [l for l in rows if not any(w in l["reason"].lower()[:60] for w in DRAFTS)]
    best = max(firm or rows, key=lambda l: (l["effective_on"], l["reported_on"], int(l["limit_id"].split("_")[-1])), default=None)
    return None if best is None or best["max_spend_usd"] is None else float(best["max_spend_usd"])


def near(a, b, tol=0.011):
    return a is b or (a is not None and b is not None and abs(float(a) - float(b)) <= tol)


def check_case(q, p, trace=None):
    """Return (verdict, failures, notes). Everything is recomputed here from the dataset; the engine is not imported."""
    fails, notes = [], []
    low = lambda t: re.sub(r"\bAd_(\d+)", r"ad_\1", t or "")  # "Ad_54" at a sentence start is the same id
    p = {**p, "rationale": low(p["rationale"]),
         "comparisons_json": [{**c, "finding": low(c["finding"])} if c.get("finding") else c for c in p["comparisons_json"]]}
    as_of, budget, limit = q["as_of"], float(q["budget_usd"]), float(q["secondary_limit_pct"])
    scopes = {s["scope_id"]: s for s in data.scopes(q["case_id"])}
    eligible = {k for k, s in scopes.items() if str(s["eligible"]) == "1"}
    allocs, rationale = p["allocations_json"], p["rationale"] or ""
    key = lambda x: (x["ad_variant_id"], x["scope"]["scope_id"])
    got = {key(a): float(a["allocation_usd"]) for a in allocs}

    # --- Decision: money
    total = sum(float(a["allocation_usd"]) for a in allocs)
    if len(got) != len(allocs):
        fails.append("an ad and placement is funded twice")
    if any(v <= 0 for v in got.values()):
        fails.append("an allocation is zero or negative")
    if total > budget + 1e-6:
        fails.append(f"allocations {total} exceed budget {budget}")
    if abs(budget - total - float(p["unallocated_budget_usd"])) > 0.01:
        fails.append("unallocated_budget_usd does not equal budget minus allocations")
    used = {}
    for (ad, sid), usd in got.items():
        used[sid] = used.get(sid, 0) + usd
        if sid not in scopes:
            fails.append(f"{sid} is not a scope of this case")
        elif sid not in eligible:
            fails.append(f"{sid} is not eligible")
        else:
            cap = ad_limit(sid, ad, as_of)
            if cap is not None and usd > cap + 1e-6:
                fails.append(f"{ad} in {sid} gets {usd}, above its ad limit {cap}")
    for sid, usd in used.items():
        cap = (scopes.get(sid) or {}).get("max_spend_usd")
        if cap is not None and usd > cap + 1e-6:
            fails.append(f"{sid} total {usd} exceeds scope cap {cap}")

    # --- Reasoning: every eligible ad and placement has a metric row that recomputes from the records
    metrics = {key(m): m for m in p["decision_metrics_json"]}
    cells = {}
    for sid in eligible:
        for d in data.deliveries(sid):
            if d["delivery_date"] <= as_of and (ADS.get(d["ad_id"]) or {}).get("ad_source") == "campaign":
                cells.setdefault((d["ad_id"], sid), []).append(d)
    truth, ids = {}, [r["source_id"] for r in p["evidence_refs_json"]]
    floor = re.search(r"Require at least (\d+) confirmed outcomes", q["question"])
    for k, ds in cells.items():
        m, t = metrics.get(k), recompute(q, k[0], ds)
        if m is None:
            fails.append(f"no metric row for {k[0]} in {k[1]}")
            continue
        s = m["secondary"]
        audit = s.get("basis", "").startswith("worst case")
        if audit and not near(s["value"], s.get("worst_case")):
            fails.append(f"{k[0]}: open-audit value is not its worst case")
        rate = s["value"] if audit else t["rate"]
        if any(x in m for x in ("spend_usd", "qualifying_outcomes")) and (  # optional fields: checked when present
                not near(m.get("spend_usd", t["spend"]), t["spend"]) or not near(m.get("qualifying_outcomes", t["outcomes"]), t["outcomes"])):
            fails.append(f"{k[0]} in {k[1]}: spend or outcomes do not recompute ({t['spend']}, {t['outcomes']})")
        proj = m.get("projection")
        if proj is not None:
            price = ad_limit(k[1], k[0], as_of)
            want = int(price / t["spend"] * (t["outcomes"] or 0) + 1e-9) if price and t["spend"] else None
            if want is None or proj.get("projected_outcomes") != want:
                fails.append(f"{k[0]} in {k[1]}: projected outcomes should be {want}")
        if not (near(m["primary"]["value"], t["primary"]) or proj is not None or q["incentive_cost_usd"]):
            fails.append(f"{k[0]} in {k[1]}: primary metric does not recompute ({t['primary']})")
        if t["primary"] is not None and m["primary"]["status"] == "pending" or s["status"] == "pending" and rate is not None:
            fails.append(f"{k[0]} in {k[1]}: a settled metric is marked pending")
        if m["primary"]["status"] == "confirmed" and m["primary"]["value"] is None:
            fails.append(f"{k[0]} in {k[1]}: a confirmed primary metric has no value")
        if not near(s["value"], rate):
            fails.append(f"{k[0]} in {k[1]}: secondary rate does not recompute ({rate})")
        meets = None if rate is None else (round(rate, 6) <= limit if q["secondary_operator"] == "<=" else round(rate, 6) >= limit)
        if s["meets_limit"] is not meets:
            fails.append(f"{k[0]} in {k[1]}: meets_limit should be {meets}")
        gate = (m.get("creative_requirement") or {}).get("complies", True)
        label = next((l for l in LABELS if l["ad"] == k[0] and l["requirement"] in requirement_text(q, k)), None)
        if requirement_text(q, k) and not m.get("creative_requirement") and k in got:
            fails.append(f"{k[0]} in {k[1]} is funded under a creative requirement with no recorded check")
        seen = label["complies"] if label is not None else rc.reviewed_verdict(k[0], requirement_text(q, k) or in_force(q, k))
        if seen is not None and m.get("creative_requirement") and seen != gate:
            (fails if k in got or seen else notes).append(
                f"{k[0]} in {k[1]}: creative verdict disagrees with the reviewed label" + ("" if k in got or seen else " (not funded either way)"))
            gate = seen
        ok = meets is True and t["outcomes"] is not None and gate and (t["primary"] is not None or "projection" in m or q["incentive_cost_usd"]) \
            and t["outcomes"] >= (int(floor.group(1)) if floor else 0)
        truth[k] = {**t, "ok": bool(ok)}
        if k in got:
            if meets is not True:
                fails.append(f"funded {k[0]} without a passing secondary metric")
            if t["outcomes"] is None:
                fails.append(f"funded {k[0]} on an unsettled primary metric")
            elif t["primary"] is None and "projection" not in m and not q["incentive_cost_usd"]:
                fails.append(f"funded {k[0]}, whose primary metric cannot be computed (no settled outcomes)")
            if t["primary"] is not None and m["primary"]["status"] != "confirmed":
                fails.append(f"funded {k[0]}: a settled primary metric is marked {m['primary']['status']}")
            if not gate:
                fails.append(f"funded {k[0]} although its creative does not meet the placement requirement")
            if not t["reports"] <= set(ids):
                fails.append(f"reports behind funded {k[0]} are not cited")
    for k in got:
        if k not in cells and k[1] in eligible:
            fails.append(f"{k[0]} has no delivery in {k[1]} at the cutoff")

    # --- Decision: the plan follows the client's objective and leaves no usable room (open-budget requests)
    if not SPECIAL.search(q["question"]) and not q["incentive_cost_usd"]:
        left = budget - total

        def rank(k):
            t = truth[k]
            return t["primary"] if q["objective"] == "cost_per_outcome" else -t["primary"] / t["spend"]

        for k, t in truth.items():
            if not t["ok"]:
                continue
            caps = [x for x in (scopes[k[1]]["max_spend_usd"], ) if x is not None]
            room = min([float(x) - used.get(k[1], 0) for x in caps] or [budget])
            own = ad_limit(k[1], k[0], as_of)
            own = budget if own is None else own - got.get(k, 0)
            if min(room, own, left) > 0.5:
                fails.append(f"${left:.0f} left although {k[0]} in {k[1]} passes every check and has room")
            for f in got:
                if f in truth and f != k and truth[f]["primary"] is not None and rank(k) < rank(f) - 1e-9 and own > 0.5 \
                        and (f[1] == k[1] or room > 0.5):
                    fails.append(f"{k[0]} in {k[1]} is better on the objective than funded {f[0]} in {f[1]} and has room")

    # Requests with fixed blocks, options or a shared cap: an empty plan needs a reason in the numbers.
    elif not got:
        for k, t in truth.items():
            price = ad_limit(k[1], k[0], as_of)
            if "shared cap" in q["question"]:
                worth = t["ok"]
            elif re.search(r"fixed booking options", q["question"]):
                worth = True
            else:
                n = int((price or 0) / t["spend"] * (t["outcomes"] or 0) + 1e-9) if t["spend"] else 0
                note = max((l for l in data.limits(k[1]) if l["ad_id"] == k[0] and l["effective_on"] <= as_of
                            and "Contribution is $" in l["reason"]), key=lambda l: l["effective_on"], default=None)
                gain = float(re.search(r"Contribution is \$([\d.]+)", note["reason"]).group(1)) if note else None
                worth = t["ok"] and (n * (gain - float(q["incentive_cost_usd"] or 0)) > price if gain is not None
                                     else n > 0 and q["objective"] != "net_value")
            if worth:
                fails.append(f"nothing is funded although {k[0]} in {k[1]} qualifies")
                break

    if re.search(r"full-budget alternatives|Book at most one complete block", q["question"]):
        fails += rc.blocks(q, truth, ad_limit, got, budget)
    elif "fixed booking options" in q["question"]:
        fails += rc.options(q, got)
    elif "shared cap covers" in q["question"]:
        fails += rc.shared_cap(q, got, truth, scopes, ad_limit, budget)

    # --- Evidence: sources exist and were visible
    if q["case_id"] not in ids:
        fails.append("request not cited")
    for sid in ids:
        if sid in REPORTS and REPORTS[sid]["reported_on"] > as_of:
            fails.append(f"{sid} cited but published after the cutoff")
        elif sid in LIMITS and LIMITS[sid]["effective_on"] > as_of:
            fails.append(f"{sid} limit cited before it takes effect")
        elif sid in DELIVS and DELIVS[sid]["delivery_date"] > as_of:
            fails.append(f"{sid} delivery after the cutoff")
        elif not any(sid in x for x in (REPORTS, LIMITS, DELIVS, TESTS, SEGS, ADS, scopes, BRIEFS)) and sid != q["case_id"]:
            fails.append(f"unknown source {sid}")

    # --- Reasoning: completed and proposed comparisons
    mine = {d["delivery_id"] for sid in scopes for d in data.deliveries(sid)}
    due = {t["comparison_id"] for t in data.table("ab_tests") if t["delivery_id"] in mine and t["reported_on"] <= as_of}
    shown = [c["comparison_id"] for c in p["comparisons_json"] if c["status"] == "analyzed"]
    if sorted(shown) != sorted(due):
        fails.append(f"completed comparisons reported {shown}, available {sorted(due)}")
    for c in p["comparisons_json"]:
        if c["status"] == "analyzed":
            arms = {}
            for t in data.table("ab_tests"):
                if t["comparison_id"] == c["comparison_id"]:
                    arms.setdefault(t["arm_id"], set()).add(t["delivery_id"])
            if "arm_results" not in c:  # optional detail beyond the output contract
                continue
            if {r["arm_id"] for r in c.get("arm_results", [])} != set(arms):
                fails.append(f"{c['comparison_id']}: arm results do not cover the test's arms")
            for r in c.get("arm_results", []):
                if not set(r["delivery_ids"]) <= arms.get(r["arm_id"], set()):
                    fails.append(f"{c['comparison_id']} {r['arm_id']}: deliveries are not this arm's")
                    continue
                ds = [DELIVS[d] for d in r["delivery_ids"]]
                if len({d["scope_id"] for d in ds}) > 1:
                    fails.append(f"{c['comparison_id']} {r['arm_id']}: pools deliveries from different placements")
                t = recompute(q, r["ad_variant_id"], ds)
                if not (near(r["spend_usd"], t["spend"]) and near(r["qualifying_outcomes"], t["outcomes"])
                        and (r["secondary"].get("basis") or near(r["secondary"]["value"], t["rate"]))):
                    fails.append(f"{c['comparison_id']} {r['arm_id']}: results do not recompute")
                if f"{float(r['spend_usd']):.2f}".rstrip("0").rstrip(".") not in c["finding"].replace(",", ""):
                    fails.append(f"{c['comparison_id']} {r['arm_id']}: the finding does not state its spend")
        else:
            if not c.get("varied") or not c.get("held_fixed") or not c.get("decision_rule") or len(c.get("arms", [])) < 2:
                fails.append("proposed test lacks arms / varied / held_fixed / decision_rule")
            if "scope" in c and (c.get("scope") or {}).get("scope_id") not in eligible:
                fails.append("proposed test runs in a placement that is not eligible")
            if "estimated_cost_usd" in c:
                if c["fits_budget"] != (c["estimated_cost_usd"] <= c["available_for_test_usd"]):
                    fails.append("fits_budget inconsistent with its own numbers")
                if abs(c["available_for_test_usd"] - float(p["unallocated_budget_usd"])) > 0.01:
                    fails.append("available_for_test_usd is not the budget left after rollout")
    for cr in p["creative_recommendations_json"]:
        if cr.get("source_id") and cr["source_id"] not in ids:
            fails.append(f"creative source {cr['source_id']} not in evidence refs")
        if not cr.get("reference"):
            notes.append(f"creative recommendation for {cr.get('ad_variant_id')} has no reference")

    # --- Reasoning: the rationale names this plan and nothing invented
    known = {d["ad_id"] for sid in scopes for d in data.deliveries(sid)} | \
            {a["ad_id"] for a in ADS.values() if a["campaign_id"] == q["campaign_id"]}
    strange = set(re.findall(r"\bad_\d+", rationale.lower())) - known
    if strange:
        fails.append(f"rationale names ads outside this request: {sorted(strange)}")
    for (ad, _), usd in got.items():
        if ad not in rationale.lower() or not re.search(rf"\${_n(usd)}(?![\d])", rationale.replace(",", "")):
            fails.append(f"rationale does not state {ad} and its ${_n(usd)}")
    wrong = funding_claims(rationale) - {k[0] for k in got}
    if wrong:
        fails.append(f"rationale says to fund {sorted(wrong)}, which the plan does not")
    if got and re.search(r"\bnothing can go live|\bno (?:paid )?(?:ad|unit) (?:can|is funded|into|should)", rationale, re.I):
        fails.append("rationale says nothing is funded, but the plan funds an ad")
    if not got and not re.search(r"unallocated|nothing|not (?:fund|spend|release|reserve|book)|no (?:ad|spend)|neither|hold|\$0", rationale, re.I):
        fails.append("rationale does not say that nothing is funded")
    if re.search(r"\b(?:fulfilled|per|paid) orders?\b", rationale, re.I) and not re.search(r"order|unit", q["success_event"]) \
            and not re.search(r"\borders?\b", q["question"]):
        fails.append("rationale counts orders, but this client counts " + q["success_event"].replace("_", " "))
    fails += deep_checks(q, p, eligible, got)
    fails += rc.citations(q, p, cells, got, truth) + rc.creative(q, p) + rc.limit_claims(q, rationale)
    fails += rc.cheaper_elsewhere(q, p, truth, recompute) + rc.served(q, p)
    results = list(truth.values())
    for c in p["comparisons_json"]:
        if c["status"] == "analyzed":
            fails += rc.completed(q, c, recompute)
            results += [recompute(q, r["ad_variant_id"], [DELIVS[d] for d in r["delivery_ids"]]) for r in c.get("arm_results", [])]
            z = rc.primary_noise(q, c, recompute)
            if z is not None and z < 1.96 and not re.search(r"noise|chance|inconclusive|too (?:small|few)|not (?:conclusive|clear)", c["finding"].split("is within noise.")[-1]):
                notes.append(f"{c['comparison_id']}: the outcome difference is within chance (z={z:.1f}) and the finding does not say so")
        else:
            fails += rc.design(q, c)
    fails += rc.figures(q, p, results, recompute)
    fails += rc.counts(q, p, truth, recompute) + rc.own_figures(q, p, truth, recompute) + rc.status_claims(q, p, truth) + rc.paired_figures(q, p, recompute)
    fails += rc.evidence_scope(q, p, got) + rc.units(q, p) + rc.direction_words(q, p, truth) + rc.requirement_evidence(q, p) \
        + rc.recommendation_fits_test(p) + rc.note_matches(q, p) + rc.wrong_ad_notes(q, p) + rc.budget_claims(q, p) \
        + rc.superseded_citations(q, p) + rc.settled_claims(q, p, truth, recompute) + rc.foreign_rows(q, p, recompute)
    for c in p["comparisons_json"]:  # figures in a test's narrative belong to the ad they are stated for
        if c["status"] == "analyzed" and c.get("finding"):
            story = {**p, "rationale": c["finding"].split("within noise.")[-1] if "arm_results" in c else c["finding"]}
            fails += [f"{c['comparison_id']}: " + x for x in rc.own_figures(q, story, truth, recompute) + rc.paired_figures(q, story, recompute)]
    for c in p["comparisons_json"]:
        if c["status"] == "analyzed" and "arm_results" in c:
            fails += rc.test_logic(q, p, c, recompute)
        elif c["status"] == "proposed":
            fails += rc.rule_logic(q, c, [t["rate"] for t in truth.values()]) + rc.arms_differ(c) + rc.repeats_completed(q, p, c, recompute) + rc.quoted_fields(q, c, quoted_costs(q))
    f2, n2 = rc.retrieval(q, p, trace)
    fails, notes = fails + f2, notes + n2
    # House style, not the output contract: the organizers' worked plans do not follow these, so they are notes.
    style = [f for f in fails if STYLE.search(f)]
    fails, notes = [f for f in fails if f not in style], notes + style
    return ("FAIL" if fails else "PASS"), fails, notes


STYLE = re.compile(r"rationale does not (?:state|tie) ad_|gives no figure from the records|funded placement \S+ is not cited|no delivery behind funded|part of the comparison, are not cited|campaign brief is not cited|the note on \S+ does not describe it")
LABELS = json.load(open(HERE / "reviewed_labels.json", encoding="utf-8"))["reviews"]
ASKS_TEST = re.compile(r"propos|A/B|experiment|testable|creative test|draft creative question|"
                       r"\b(?:a|an|the|one|single|controlled|text-only|new)\s+(?:[\w/-]+\s+)?test\b(?!-mode| drive)", re.I)


def in_force(q, k):
    """Text of the signed note in force for this ad and placement."""
    rows = [l for l in data.limits(k[1]) if l["ad_id"] == k[0] and l["effective_on"] <= q["as_of"] and l["reported_on"] <= q["as_of"]]
    firm = [l for l in rows if not any(w in l["reason"].lower()[:60] for w in DRAFTS)]
    best = max(firm or rows, key=lambda l: (l["effective_on"], l["reported_on"], int(l["limit_id"].split("_")[-1])), default=None)
    return best["reason"] if best else ""


def requirement_text(q, k):
    """The creative condition on this ad here: the signed note in force, or the request's own sentence."""
    note = in_force(q, k)
    text = note if "result date" not in note and re.search(
        r"\b(?:must|requires?|needs|cleared only|cleared for|only cleared|only (?:the |approved )|is not approved|not in this booking|"
        r"uses (?:Book Now|Learn More)|caption-only|visible|silent graphic cut|crop|accepts exactly|reserved for|is the version|"
        r"approved presentation|excluded|outside this|can safely show|is not the accepted)\b", note, re.I) else ""
    m = re.search(r"Placement approval requires the shipped creative to use (.+?)\.", q["question"])
    return text + (" " + m.group(1) if m else "")


def quoted_costs(q):
    """Test costs that the signed quotes in force for this request allow."""
    out = set()
    for s in data.scopes(q["case_id"]):
        for l in data.limits(s["scope_id"]):
            t = l["reason"]
            if l["effective_on"] > q["as_of"] or "result date" not in t:
                continue
            m = re.search(r"\$(\d+(?:\.\d+)?) for each arm and the experiment readout setup is \$(\d+(?:\.\d+)?) once", t)
            if m:
                out.add(2 * float(m.group(1)) + float(m.group(2)))
            m = re.search(r"Media is \$(\d+(?:\.\d+)?) per arm with no setup charge", t)
            if m:
                out.add(2 * float(m.group(1)))
            out |= {float(x) for x in re.findall(r"costs \$(\d+(?:\.\d+)?) total", t)}
    return out


def campaign_brief(q):
    for b in sorted((data.DATA / "campaign_briefs").glob("*.md")):
        if q["campaign_id"] in b.read_text(encoding="utf-8"):
            return f"campaign_briefs/{b.name}"


def deep_checks(q, p, eligible, got):
    """Checks that recompute from the request and records rather than trusting the plan's own fields."""
    out, as_of = [], q["as_of"]
    out += [f"the rationale does not {g}" for g in coverage_gaps(q["question"], p["rationale"])]
    limit = float(q["secondary_limit_pct"])
    for m in p["decision_metrics_json"]:
        k = (m["ad_variant_id"], m["scope"]["scope_id"])
        if m["primary"]["name"] != q["objective"] or m["secondary"]["name"] != q["secondary_metric"]:
            out.append(f"{k[0]}: metric names do not match the request")
        if not near(m["secondary"]["limit"], limit) or m["secondary"]["operator"] != q["secondary_operator"]:
            out.append(f"{k[0]}: secondary limit or operator differs from the request")
        if m["primary"]["status"] == "confirmed" and "qualifying_outcomes" in m and m["qualifying_outcomes"] is None:
            out.append(f"{k[0]}: primary marked confirmed but its outcomes are not settled")
        if m["secondary"]["status"] == "confirmed" and m["secondary"]["value"] is None:
            out.append(f"{k[0]}: secondary marked confirmed without a value")
    brief = campaign_brief(q)
    ids = [r["source_id"] for r in p["evidence_refs_json"]]
    if brief and brief not in ids:
        out.append("the client's campaign brief is not cited")
    out += [f"cites another client's brief {b}" for b in ids if b.startswith("campaign_briefs/") and b != brief]
    rationale = p["rationale"] or ""
    body = json.dumps({k: p[k] for k in ("decision_metrics_json", "comparisons_json")}) + q["question"]
    nums = {n for n in re.findall(r"\d+(?:\.\d+)?", re.sub(r"\b[a-z-]+[_-]\d+\b", " ", rationale.replace(",", "")))
            if n not in {str(_n(u)) for u in got.values()} and float(n) not in {float(u) for u in got.values()}}
    vocab = _words(" ".join([q["secondary_metric"], q["success_event"], q["objective"], "limit cost cheaper eligible pending settled"]
                            + [s["region"] or "" for s in data.scopes(q["case_id"])]).replace("_", " "))
    if len(rationale.split()) < 10 or not (vocab & _words(rationale)):
        out.append("the rationale does not engage with this request's records")
    elif not any(re.search(rf"(?<![\d.]){re.escape(n)}(?![\d])", body) for n in nums):
        out.append("the rationale gives no figure from the records beyond the amounts")
    rationale = p["rationale"] or ""
    for (ad, sid), usd in got.items():
        near_ad = [x.start() for x in re.finditer(rf"\b{ad}\b", rationale, re.I)]
        if near_ad and not any(re.search(rf"\${_n(usd)}\b", rationale.replace(",", "")[max(0, i - 90):i + 120]) for i in near_ad):
            out.append(f"rationale does not tie {ad} to its ${_n(usd)}")
        # "Fund ad_A ... $X": the first funded amount after an ad, before another ad is named, must be that ad's own
        own = {_n(u) for (a, _), u in got.items() if a == ad}
        others = {_n(u) for (a, _), u in got.items() if a != ad} - own
        for x in re.finditer(rf"\b{ad}\b(?:(?!\bad_\d+)[^.;$])*\$(\d+(?:\.\d+)?)", rationale.replace(",", ""), re.I):
            lead = re.search(r"\$(\d+(?:\.\d+)?) (?:more )?(?:to|on|into|behind|for|in) $", rationale.replace(",", "")[:x.start()], re.I)
            if lead and lead.group(1) in {str(o) for o in own | others}:  # "$X to ad_A": the amount comes first
                if lead.group(1) not in {str(o) for o in own}:
                    out.append(f"rationale gives {ad} another ad's amount (${lead.group(1)})")
            elif x.group(1) in {str(o) for o in others}:
                out.append(f"rationale gives {ad} another ad's amount (${x.group(1)})")
    camp = {a["ad_id"] for a in ADS.values() if a["campaign_id"] == q["campaign_id"]} | {k[0] for k in got}
    for sid in eligible:
        camp |= {d["ad_id"] for d in data.deliveries(sid)}
    proposed = [c for c in p["comparisons_json"] if c["status"] == "proposed"]
    asks = ASKS_TEST.search(re.sub(r"test[- ]mode|test[- ]drives?|the historical test", " ", q["question"]))
    zero = re.search(r"follow-up creative test for (ad_\d+) only if the current cohort has a settled count of zero", q["question"])
    if zero:
        settled_zero = any(m["ad_variant_id"] == zero.group(1) and m.get("qualifying_outcomes") == 0 for m in p["decision_metrics_json"])
        if settled_zero != bool(proposed):
            out.append("the follow-up test does not follow the account note's settled-zero condition")
    if asks and not proposed and not re.search(r"settled count of zero", q["question"]):
        out.append("the request asks for a test or creative follow-up, but none is proposed")
    for cr in p["creative_recommendations_json"]:
        if cr.get("ad_variant_id") and cr["ad_variant_id"] not in camp:
            out.append(f"creative recommendation names {cr['ad_variant_id']}, which is not this client's ad")
    for c in proposed:
        if len(c.get("varied") or []) != 1:
            out.append("a proposed test must vary exactly one thing")
        v = " ".join(c.get("varied") or []).lower().split("(today")[0]
        syn = {"cta": "cta", "copy": "copy", "caption": "copy", "line": "copy", "sentence": "copy", "wording": "copy",
               "headline": "headline", "image": "image", "opening": "opening"}
        order = ["image", "opening", "cta", "headline", "copy", "caption", "line", "sentence", "wording"]
        w = next((w for w in order if re.search(rf"\b{w}\b", v)), None)  # the element varied; "line inside the image" is image
        bare = {h.strip().lower() for h in c.get("held_fixed") or []} & {x for x in order if re.search(rf"\b{x}\b", v)}
        if bare and not re.search(r"\binside the image\b|\bin the image\b", v):
            out.append(f"proposed test varies the {min(bare)} but also lists it as held fixed")
        elif w and "typed prompt" not in v and any(re.match(rf"(?:the |same |current )*{k}\b(?!-only)", h.lower())
                     for h in c.get("held_fixed") or [] for k, kk in syn.items() if kk == syn[w]):
            out.append(f"proposed test varies the {w} but also lists it as held fixed")
        per = re.search(r"\$(\d+(?:\.\d+)?) of media (?:per|for each) arm(?: plus a one-time \$(\d+(?:\.\d+)?) setup fee)?|\$(\d+)-per-arm minimum", q["question"])
        if per and "estimated_cost_usd" in c:
            want = 2 * float(per.group(1) or per.group(3)) + float(per.group(2) or 0)
            if not near(c["estimated_cost_usd"], want):
                out.append(f"test cost should be ${_n(want)} from the request's own prices")
        quote = quoted_costs(q)
        if quote and "estimated_cost_usd" in c and not any(near(c["estimated_cost_usd"], x) for x in quote):
            out.append(f"test cost does not match the signed quote ({sorted(quote)})")
        if per and "estimated_cost_usd" not in c:
            out.append("the request prices the test, but no cost is given")
        if all(x in c for x in ("start_date", "delivery_days", "review_days", "result_date")):
            import datetime as dt
            want = (dt.date.fromisoformat(c["start_date"]) + dt.timedelta(days=c["delivery_days"] + c["review_days"])).isoformat()
            if c["result_date"] != want:
                out.append(f"test result date should be {want}")
        if "fits_deadline" in c and "result_needed_by" in c and c["fits_deadline"] != (c["result_date"] <= c["result_needed_by"]):
            out.append("fits_deadline disagrees with the test's own dates")
    for c in p["comparisons_json"]:
        if c["status"] == "analyzed":
            for r in c.get("arm_results", []):
                if f"{r['arm_id']} ({r['ad_variant_id']}" not in c["finding"]:
                    out.append(f"{c['comparison_id']}: finding does not report {r['arm_id']} as {r['ad_variant_id']}")
    return out


def _n(x):
    return int(x) if float(x) == int(float(x)) else x


def gold_compare(plans):
    """Field-level comparison with the worked sample plans (status, field and sequence accuracy)."""
    gold = {r["case_id"]: r for r in csv.DictReader(open(data.DATA / "sample_output.csv", encoding="utf-8"))}
    J = lambda r, k: json.loads(r[k]) if isinstance(r[k], str) else r[k]
    key = lambda a: (a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"]))
    res, fields = {}, {}

    def tally(name, ok):
        fields.setdefault(name, []).append(bool(ok))

    for p in plans:
        g = gold.get(p["case_id"])
        if not g:
            continue
        ga, pa = J(g, "allocations_json"), p["allocations_json"]
        status = sorted(map(key, pa)) == sorted(map(key, ga))
        res[p["case_id"]] = status
        tally("allocations (ad, scope, amount): status accuracy", status)
        tally("allocations in the same order (sequence accuracy)", list(map(key, pa)) == list(map(key, ga)))
        tally("unallocated_budget_usd", abs(float(p["unallocated_budget_usd"]) - float(g["unallocated_budget_usd"])) < 0.01)
        gd = {(m["ad_variant_id"], m["scope"]["scope_id"]): m for m in J(g, "decision_metrics_json")}
        pd = {(m["ad_variant_id"], m["scope"]["scope_id"]): m for m in p["decision_metrics_json"]}
        for k, gm in gd.items():
            pm = pd.get(k)
            tally("decision_metrics rows present", pm is not None)
            if pm:
                for part in ("primary", "secondary"):
                    a, b = gm[part]["value"], pm[part]["value"]
                    tally(f"{part} value", a == b or (a is not None and b is not None and abs(a - b) < 0.011))
                    tally(f"{part} status", gm[part]["status"] == pm[part]["status"])
                tally("secondary meets_limit", gm["secondary"]["meets_limit"] == pm["secondary"]["meets_limit"])
        gc, pc = J(g, "comparisons_json"), p["comparisons_json"]
        tally("analyzed comparisons", sorted(c["comparison_id"] for c in gc if c["status"] == "analyzed")
              == sorted(c["comparison_id"] for c in pc if c["status"] == "analyzed"))
        tally("proposed test present", any(c["status"] == "proposed" for c in gc) == any(c["status"] == "proposed" for c in pc))
        gp = next((c for c in gc if c["status"] == "proposed"), {})
        pp = next((c for c in pc if c["status"] == "proposed"), {})
        for f in ("estimated_cost_usd", "available_for_test_usd", "fits_budget", "fits_deadline"):
            if f in gp:
                tally(f"proposed test {f}", pp.get(f) == gp[f])
        gcr, pcr = J(g, "creative_recommendations_json"), p["creative_recommendations_json"]
        tally("creative recommendation present", bool(gcr) == bool(pcr))
        if gcr and pcr:
            tally("creative recommendation on the same ad", gcr[0].get("ad_variant_id") == pcr[0].get("ad_variant_id"))
        ge = {r["source_id"] for r in J(g, "evidence_refs_json")}
        pe = {r["source_id"] for r in p["evidence_refs_json"]}
        fields.setdefault("_ev", []).append((len(ge & pe), len(ge), len(pe)))
    return res, fields


def agent_section(reqs, plans, traces):
    if not traces:
        return []
    if not any(t.get("steps") for t in traces):
        return ["## Agent behaviour", "",
                "The agent did not run for this output, so there is no retrieval to check.", ""]
    import re
    sys.path.insert(0, str(HERE.parent))
    import plan as plan_mod
    n = len(traces)
    decided = [t for t in traces if t.get("decisions")]
    fb = collections.Counter(re.sub(r"\d[\d,.]*|ad_\d+", "N", f.split(":")[0]) for t in traces for f in t.get("fallbacks", []))
    tools = collections.Counter(s["tool"] for t in traces for s in t.get("steps", []))
    agree = [bool(t["decisions"]["propose_test"]) == plan_mod.wants_test(q)
             for q, t in zip(reqs, traces) if t.get("decisions")]
    out = ["## Agent behaviour", "",
           f"- Plans submitted by the agent: {len(decided)}/{n}; the rest used the deterministic plan.",
           f"- Tool calls: " + ", ".join(f"{k} {v}" for k, v in tools.most_common()) + ".",
           f"- Test decision agrees with the rule-based detector in {sum(agree)}/{len(agree)} cases. Where they differ,"
           " a test is proposed if either asks for one: the agent can add a test the rules missed but cannot drop one"
           " the request explicitly asks for.",
           f"- Plans the validator sent back and the agent corrected: "
           f"{sum(1 for t in traces if any(s.get('rejected') for s in t.get('steps', [])) and not t.get('fallbacks'))}.",
           "- Fallbacks (the validator rejected a model output and the deterministic version was used): "
           + (", ".join(f"{k} {v}" for k, v in fb.most_common()) if fb else "none") + ".", ""]
    pr = [rc.retrieval(q, p, t) for q, p, t in zip(reqs, plans, traces)]
    tests = sum(any(c["status"] == "analyzed" for c in p["comparisons_json"]) for p in plans)
    recs = sum(len(p["creative_recommendations_json"]) for p in plans)
    out += ["### Retrieval: what the agent opened against what its answer uses", "",
            f"- Decided without reading performance data: {sum(any('performance data' in x for x in f) for f, _ in pr)} of {n}.",
            f"- Reported a completed test it never opened: {sum(any('never opened' in x for x in f) for f, _ in pr)} of {tests}.",
            f"- Recommended a creative change without opening that ad's media notes: {sum(any('media notes' in x for x in m) for _, m in pr)} of {recs}.",
            f"- Opened the campaign brief: {tools.get('get_brief', 0)} of {n}. Every row cites the brief because code adds that citation (it holds "
            "the goal and qualifying outcome that the request repeats), so the citation does not show that the agent read it.", ""]
    return out


def label_section(plans):
    """Agreement of the visual creative check with the agent-reviewed labels."""
    labels = json.load(open(HERE / "reviewed_labels.json", encoding="utf-8"))["reviews"]
    rows = []
    for p in plans:
        for c in p.get("_cells", []):
            g = c.get("_gate")
            lim = c.get("_limit")
            if not g or not lim:
                continue
            lab = next((l for l in labels if l["ad"] == c["ad_variant_id"] and l["requirement"] in lim["reason"]), None)
            if lab:
                rows.append((p["case_id"], c["ad_variant_id"], lab["complies"], g["complies"], g.get("by")))
    if not rows:
        return []
    ok = sum(a == b for _, _, a, b, _ in rows)
    manual = sum(1 for *_, by in rows if by == "manual review")
    out = ["## Visual creative checks against reviewed labels", "",
           f"{ok}/{len(rows)} checks agree with the verdicts the coding agent reached by viewing the media."]
    if manual:
        out += ["", f"Not an accuracy measure in this run: {manual} of these checks used the manual-review verdicts "
                "(no model available), which come from the same review as the labels. The model-based figure from the "
                "last complete agent run was 17/18 (only case_75 differed)."]
    out += ["", "Disagreements:", ""]
    out += [f"- {c} {ad}: label {'complies' if a else 'fails'}, run said {'complies' if b else 'fails'} ({by})"
            for c, ad, a, b, by in rows if a != b] or ["- none"]
    return out + [""]


STATIC = """## Own test cases (`code/test_engine.py`, offline)

This list is written by hand; `test_engine.py` asserts each item and exits with an error if one breaks.

1. Sample allocations: all 37 worked plans reproduced by the rules path.
2. Full-block reservation (case_59): floor(135 / 1,024.20 x 160) = 21 orders, x (9.20 - 0.55) - 135 = 46.65; ad_101 booked.
3. Shared cap across two ads (case_82): allocations sum to the $110 cap effective at the cutoff, not the $125 budget.
4. Test-slot timing (ad-limit_698): standard slot settles 2026-02-26, accelerated 2026-02-25.
5. Confirmed zero (case_55): a settled zero count is reported as 0, not null.
6. Fixed booking options (case_293, 442), open audit worst case (642, 643), signed count over dashboard (323).
7. Request-stated creative (case_132, 516) and storefront address with and without the signed crop (638, 639).
8. Completed-test pooling: clean roster pooled (case_457), out-of-placement refill excluded (case_52).
9. Creative timestamp (case_394): the video-opening recommendation cites 00:04 and a video-segment report.

## Failures found and fixes during development (written by hand, not computed)

| failure | how it was found | fix |
|---|---|---|
| A scope could fund only one ad, so a capped ad left scope room unused | 2 sample allocation misses | fill each scope across ads up to its cap |
| Preliminary or superseded limits beat signed ones | limit audit on the scored set | signed limits win over provisional ones |
| Confirmed zero outcome counts written as null | judge review of case_55 | settled zeros are 0 |
| Test-slot pricing phrasings not recognised | 2 sample cost fields wrong | parser covers "for each arm" and "-per-arm minimum" |
| The model demanded a signed document inside the artwork | gate evidence review, 15 cases | prompt states that the requirement text is the approval |
| Multi-image galleries sent as "no media" | case_303 review | galleries sent card by card |
| One frame per second missed "first second" rules | case_237, consistent Opus disagreement | the opening second sampled at 4 fps |
| Sonnet 5.5 flipped verdicts between runs (6/7, then 4/7) | repeated runs on 7 labelled cases | visual checks moved to Opus 5.5 |
| Hand-written verdicts overrode the model | September feedback on overrides | with a model available they are never read; `--no-llm` still uses them, labelled "manual review" |
| Shipped response cache made reruns depend on stored answers | September feedback on pre-filled caches | no cache is read by a normal run; the run's own decisions ship only for `--replay`, which checks output.csv |
| Opus read "visible in the window" as "in every frame" and treated text printed in the image as a caption | full-run review of cases funding nothing (case_391, case_625) | prompt defines both; 12/13 labelled cases then correct, mirror cases unchanged |
| The agent excluded an ad in every scope for a one-scope metric failure | sample case_01 regression | agent can no longer remove ads; funding stays deterministic |
| The agent dropped tests the request asked for (cost and deadline fields lost) | 48 disagreements with the rule detector, judged case by case | the agent can add a test, never drop one the request asks for |
| Rationale validator rejected correct arithmetic (sums, complements, ratios) and missed hedging | 16 of 37 sample rationales rejected; case_25 hedged | accepts one-step arithmetic on tool numbers; requires every funded ad and amount; rejects hedging |
| 19 agent runs crashed (a Python set in the request; a creative sent as a JSON string) | first full agent run | serialisation and parse guards |
| Tool output clipped signed notes at 220 characters, so the agent called a priced test "unpriceable" | spot check of case_138 rationale | full note text, and the engine's priced test shown to the agent |
| A failed run (API credit ran out) overwrote a good output.csv | 388 of 500 cases fell back | runs with more than 5% API failures abort without writing; every full run backs up the previous file |
| Arms spanning two deliveries were listed twice, and the assignment audit was never used | review of case_52 and case_457 | deliveries pool only inside the assigned placement; others are named and excluded; the agent states what the test supports |
| gpt-4.1 visual verdicts were weak (13/18) and gpt-5.5 varied by one case between runs (16/18) | 18 labelled requirement cases | gpt-5.5 with a majority of three answers (17/18) |
| gpt-4.1-mini skipped or miscalculated parts of the question (case_04, 25, 28) | side-by-side read against the worked plans | agent moved to gpt-5.5 |
| The creative named in the request ("must use AirPods Max 2 creative") was never read; 10 of 20 tied cases funded the wrong ad | reading every request sentence no rule parsed | request-stated creative conditions go through the same visual check; 22/22 agree with a manual reading |
| Fixed booking options were treated as open budgets (case_293, 442) | agent text mentioned a bundle the engine had no rule for; independent re-solve confirmed | options are enumerated whole, with combined and per-market limits |
| An open audit with a provable worst case was treated as pending (case_642) | same sentence review | unresolved items count against the limit; funded only if the worst case passes |
| A later operational dashboard export replaced the signed count (case_323) | independent re-solve | dashboard exports never replace signed counts |
| 285 of 500 rationales used internal wording | read-through of the first gpt-5.5 run | plain-language rule, and rejected plans go back to the agent with reasons |
| A signed note saying a silver render "is not approved" was dropped as if the note itself were unapproved (case_93) | blind review by a fresh reviewer | the filter matches only the finance phrase "not approved for the current booking" |
| 78 rationales said "fulfilled order" for demos, downloads and app opens | blind review and coverage judge | prompt, validator and evaluator check the unit the request counts |
| Proposed tests misstated the current creative, used a banned arm, or ran in an ineligible market | blind review | the agent designs the test; the validator checks the market, the arms and what is held fixed |
| This evaluator passed a plan that funded nothing and a nonsense rationale | blind review, by corrupting output.csv | rebuilt with its own recomputation; `test_evaluator.py` measures what it catches |
| The evaluator trusted fields the plan wrote about itself (creative verdict, test scope, projection) and missed wrong test costs, dates, briefs and metric names | second blind review: 21 of 22 corruptions missed | recomputed from the request and records; `test_evaluator.py` now runs 22 corruptions on the submitted rows |
| Proposed tests repeated the current opening or CTA, and parts of a question went unanswered | second blind review | the validator rejects both and sends the plan back |
| The evaluator checked fields against each other, not against the records: it passed a block booked $30 short, altered figures and invented creative references | third blind review: 23% of its 29 corruption types caught | `record_checks.py`; the reviewer's corruptions are now part of `test_evaluator.py` |
| 11 answers say a cheaper result exists in an ineligible market when none does | third blind review | the evaluator now fails them; the cause was a template sentence the agent copied, now stated only when true; the submitted rows were left as the run wrote them |
| The evaluator failed all 37 of the organizers' worked plans: it enforced this project's own style (amounts restated, brief cited, notes naming the ad) and crashed on optional fields | fourth blind review | style rules are notes; optional fields are checked only when present; `test_evaluator.py` exits with an error if a worked plan fails |
| Semantic errors passed: reports from another request, a test reported after the cutoff, a reversed decision rule, a wrong winner, "within noise" flipped, one element credited for a bundled change | fourth blind review: 2% of its 27 new corruption types caught | record-based checks by claim type; that reviewer's corruptions now run in `test_evaluator.py` |
| Four proposed tests rerun an edit that a clean completed test already settled (case_107, 479, 528, 550) | fourth blind review | the evaluator now fails them; the rows were left as the run wrote them |
| A failed visual check funded the ad anyway | blind review, by stubbing the model | the check fails closed, and failures count toward the abort threshold |
"""


def run(reqs, plans, sample=False, traces=None, sample_plans=None):
    lines = ["# Evaluation" + (" (sample requests)" if sample else ""), "",
             "`evaluate_plans.py` checks every case from evidence retrieval to the decision. It re-reads the dataset",
             "independently of the engine. FAIL means a hard rule broke or a statement is false; notes are softer issues.", ""]
    gc, fields = gold_compare(plans) if sample else gold_compare(sample_plans) if sample_plans else ({}, {})
    if gc:
        ev = fields.pop("_ev")
        lines += ["## Against the worked sample plans", "",
                  "All 37 samples were used during development, so this is development accuracy, not a held-out score.",
                  "", "| field | accuracy |", "|---|---|"]
        for k, v in fields.items():
            lines.append(f"| {k} | {sum(v)}/{len(v)} ({100 * sum(v) / len(v):.1f}%) |")
        hit, gold_n, mine_n = map(sum, zip(*ev))
        lines += [f"| evidence refs: recall | {hit}/{gold_n} ({100 * hit / gold_n:.1f}%) |",
                  f"| evidence refs: precision | {hit}/{mine_n} ({100 * hit / mine_n:.1f}%) |", ""]
    lines += agent_section(reqs, plans, traces)
    lines += label_section(plans)
    counts = {"PASS": 0, "FAIL": 0}
    body = ["## Verdict per case", "", "| case_id | verdict | reason | steps checked |", "|---|---|---|---|"]
    for i, (q, p) in enumerate(zip(reqs, plans)):
        v, fails, notes = check_case(q, p, (traces or [None] * len(reqs))[i])
        counts[v] += 1
        funded = ", ".join(f"{a['ad_variant_id']}@{a['scope']['scope_id']} ${a['allocation_usd']}" for a in p["allocations_json"]) or "nothing funded"
        reason = "; ".join(fails) if fails else f"{funded}; within eligibility, caps, budget and the secondary limit"
        if notes:
            reason += " (notes: " + "; ".join(notes[:2]) + ")"
        if sample and gc.get(q["case_id"]) is False:
            reason += " (allocation differs from the worked plan)"
        t = (traces or [None] * len(reqs))[i] or {}
        agent_bit = ""
        if t.get("steps"):
            agent_bit = " agent: " + " > ".join(s["tool"] for s in t["steps"])
            if t.get("fallbacks"):
                agent_bit += " (fallback: " + "; ".join(t["fallbacks"])[:120] + ")"
        steps = (f"evidence: {len(p['evidence_refs_json'])} refs at cutoff {q['as_of']}; reasoning: "
                 f"{len(p['decision_metrics_json'])} metric rows, {len(p['comparisons_json'])} comparisons; "
                 f"decision: {len(p['allocations_json'])} allocations, ${p['unallocated_budget_usd']} unallocated;"
                 + agent_bit)
        body.append(f"| {q['case_id']} | {v} | {reason.replace('|', '/')} | {steps.replace('|', '/')} |")
    lines += [STATIC, f"**{counts['PASS']} PASS, {counts['FAIL']} FAIL** of {len(plans)} cases.", ""] + body
    out = HERE / ("sample_evaluation.md" if sample else "evaluation.md")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"evaluation: {counts} -> {out.name}")
    if gc:
        print("sample allocations:", sum(gc.values()), "of", len(gc))
    return counts


if __name__ == "__main__":
    # Re-run the evaluator on an existing output.csv. Exit code 1 if any row is missing, extra, duplicated or fails.
    sample = "--sample" in sys.argv
    req_path = data.DATA / ("sample_marketing_requests.csv" if sample else "marketing_requests.csv")
    out_path = HERE.parent / "runs" / "sample_output.csv" if sample else data.ROOT / "output.csv"
    reqs = data.requests(req_path)
    rows = list(csv.DictReader(open(out_path, encoding="utf-8")))
    ids = [r["case_id"] for r in rows]
    want = {q["case_id"] for q in reqs}
    broken = [f"missing {sorted(want - set(ids))[:5]}"] * bool(want - set(ids)) \
        + [f"unexpected {sorted(set(ids) - want)[:5]}"] * bool(set(ids) - want) \
        + ["duplicate case_id"] * (len(ids) != len(set(ids)))
    by = {r["case_id"]: {k: (json.loads(v) if k.endswith("_json") else v) for k, v in r.items()} for r in rows}
    bad, tr = 0, HERE / ("sample_traces.jsonl" if sample else "agent_traces.jsonl")
    opened = {t["case_id"]: t["agent"] for t in map(json.loads, open(tr, encoding="utf-8"))} if tr.exists() else {}
    for q in reqs:
        if q["case_id"] in by:
            v, fails, _ = check_case(q, by[q["case_id"]], opened.get(q["case_id"]))
            bad += v == "FAIL"
            if fails:
                print(q["case_id"], "; ".join(fails[:4]))
    print(f"{len(rows)} rows, {bad} FAIL", "| file problems: " + "; ".join(broken) if broken else "")
    sys.exit(1 if bad or broken else 0)
