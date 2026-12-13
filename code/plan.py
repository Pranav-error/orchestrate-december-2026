"""Turn the engine's numbers into the eight output columns. Deterministic; the model only adds creative text."""
import re

import data
import engine
import rules

WANTS_TEST = re.compile(r"\b(propos\w*|A/B|experiment|follow-up|idea|creative brief|opening|testable|justify switching|new creative|creative test|"
                        r"what to test|would you test|test (?:the|a|an|it|one|later|next|of)\b|"
                        r"\b(?:a|an|the|one|single|controlled|text-only|creative|new|city)\s+(?:[\w/-]+\s+)?test\b)", re.I)


def _n(x):
    return int(x) if isinstance(x, float) and x == int(x) else x


def public(c):
    return {k: v for k, v in c.items() if not k.startswith("_")}


def wants_test(req):
    """Does the request itself ask for a test, an edit or a creative idea?"""
    q = re.sub(r"test[- ]mode|test[- ]drives?|the historical test|is opening a|follow-up before the review", " ", req["question"])
    return bool(WANTS_TEST.search(q)) or bool(quoted_slots(req))


def asks_keep(req):
    """Does the request ask what to keep, show or preserve in the creative?"""
    return bool(re.search(r"keep visible|preserve|should stay|must survive|need to retain|must be retained|should carry over|"
                          r"should remain|exact cue|visual cue|must be displayed", req["question"], re.I))


def clip(text, n):
    """Shorten at a word boundary."""
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def money(x):
    x = round(float(x), 2)
    s = f"{abs(x):,.0f}" if x == int(x) else f"{abs(x):,.2f}"
    return f"-${s}" if x < 0 else f"${s}"


def held_list(text):
    """What a completed test kept the same, from its own record."""
    t = text or ""
    m = re.search(r"(?:observed settings: |[Bb]oth arms shared )([^.]*)\.", t) or re.search(r"Same ([^.]*)\.", t)
    items = [x.strip() for x in re.split(r",\s*(?:and\s+)?", m.group(1))] if m else []
    if re.search(r"Offer and destination held fixed", t):
        items.append("offer and destination")
    return [x for x in items if x] or ([clip(t, 200)] if t else [])


def result_text(c):
    p, s = c["primary"], c["secondary"]
    pv = p["status"] if p["value"] is None else (money(p["value"]) if p["unit"] == "USD" else _n(p["value"]))
    sv = s["status"] if s["value"] is None else f"{_n(s['value'])}%"
    ok = {True: "meets", False: "misses", None: "cannot yet be checked against"}[s["meets_limit"]]
    outs = _n(c["qualifying_outcomes"]) if c["qualifying_outcomes"] is not None else "pending"
    return (f"spend {money(c['spend_usd'])}, {outs} qualifying outcomes, {p['name'].replace('_', ' ')} {pv}; "
            f"{s['name'].replace('_', ' ')} {sv}, which {ok} the {s['operator']} {_n(s['limit'])}% limit")


def noise_note(results, metric):
    """Plain statement of whether the arms' limited-metric rates differ beyond chance (two-proportion z-test)."""
    k = [r.get("secondary_counts") for r in results]
    if len(k) != 2 or not all(k) or not all(x["denominator"] for x in k):
        return ""
    (a, n), (b, m) = ((x["numerator"], x["denominator"]) for x in k)
    pool = (a + b) / (n + m)
    se = (pool * (1 - pool) * (1 / n + 1 / m)) ** 0.5
    z = abs(a / n - b / m) / se if se else 0.0
    counts = f"{a} of {n} versus {b} of {m}"
    if z < 1.96:
        return f"The {metric} difference ({counts}) is within noise."
    return f"The {metric} difference ({counts}) is larger than chance would explain."


def analysed_tests(req, cells):
    """Completed comparisons, one result per arm. Deliveries of an arm are pooled only when they ran in the same
    placement as the rest of the test; a delivery recorded in another placement is named and left out."""
    dels = {dl for c in cells for dl in c["_dels"]}
    report = {d["delivery_id"]: d for d in data.table("delivery_report")}
    tests = {}
    for t in data.table("ab_tests"):
        if t["delivery_id"] in dels and t["reported_on"] <= req["as_of"]:
            tests.setdefault(t["comparison_id"], []).append(t)
    out, refs = [], []
    for cid, rows in sorted(tests.items()):
        rows.sort(key=lambda t: (t["arm_id"], int(t["delivery_id"].split("_")[1])))
        main_scope = report[rows[0]["delivery_id"]]["scope_id"]
        arms = {}
        for t in rows:
            arms.setdefault(t["arm_id"], []).append(t)
        parts, results, dropped = [], [], []
        for arm_id, ts in arms.items():
            keep = [report[t["delivery_id"]] for t in ts if report[t["delivery_id"]]["scope_id"] == main_scope]
            keep = keep or [report[ts[0]["delivery_id"]]]
            kept = {d["delivery_id"] for d in keep}
            dropped += [(arm_id, report[t["delivery_id"]]) for t in ts if t["delivery_id"] not in kept]
            c = engine.cell(req, keep[0]["ad_id"], {"scope_id": keep[0]["scope_id"]}, keep)
            ids = [d["delivery_id"] for d in keep]
            how = f"{ids[0]}" if len(ids) == 1 else f"pooled {' + '.join(ids)}"
            parts.append(f"{arm_id} ({keep[0]['ad_id']}, {how}): {result_text(c)}")
            results.append({"arm_id": arm_id, "ad_variant_id": keep[0]["ad_id"], "delivery_ids": ids,
                            "spend_usd": _n(c["spend_usd"]),
                            "qualifying_outcomes": None if c["qualifying_outcomes"] is None else _n(c["qualifying_outcomes"]),
                            "primary": c["primary"], "secondary": c["secondary"]})
            refs += c["_refs"]
        for res in results:
            n = [engine.secondary_of(report[d], req["secondary_metric"], req["as_of"]) for d in res["delivery_ids"]]
            if all(x[2] == "confirmed" for x in n):
                res["secondary_counts"] = {"numerator": _n(sum(x[0] for x in n)), "denominator": _n(sum(x[1] for x in n))}
        audit = " ".join(rows[0]["assignment_method"].split())
        finding = ". ".join(parts) + "."
        for arm_id, d in dropped:
            c = engine.cell(req, d["ad_id"], {"scope_id": d["scope_id"]}, [d])
            finding += (f" {d['delivery_id']} is labelled {arm_id} but ran in {d['scope_id']}, outside the assigned "
                        f"placement ({result_text(c)}), so it is not pooled or credited to the test.")
            refs += c["_refs"]
        varied = [" ".join((rows[-1]["changed_element"] or "").split())]
        ads = [data.ad(r["ad_variant_id"]) for r in results]
        if len(ads) == 2 and "presentation" in varied[0]:
            varied += [f"{k}: {ads[0][k] or 'none'} vs {ads[1][k] or 'none'}" for k in ("media_path", "cta")
                       if ads[0][k] != ads[1][k]]
            for r in results:
                ss = [s for d in r["delivery_ids"] for s in data.segments(d)]
                if ss:
                    varied.append(f"{r['arm_id']} played {min(s['segment_start_ms'] for s in ss)}-"
                                  f"{max(s['segment_end_ms'] for s in ss)} ms")
        noise = noise_note(results, req["secondary_metric"].replace("_", " "))
        if noise:
            finding += " " + noise
        out.append({"status": "analyzed", "comparison_id": cid, "arms": list(arms), "varied": varied,
                    "held_fixed": held_list(rows[0]["held_fixed"]), "arm_results": results,
                    "excluded_deliveries": [d["delivery_id"] for _, d in dropped], "assignment_audit": audit, "finding": finding})
        refs.append(cid)
    return out, refs


def cr_state(cells, ad_id, element):
    import creative
    return creative.current_state(cells, ad_id, element)


def proposed_test(req, allocs, left, rules_, cells, creative=None, design=None):
    base = allocs[0] if allocs else None
    ad_id = (creative or {}).get("ad_variant_id") or (base["ad_variant_id"] if base else (cells[0]["ad_variant_id"] if cells else None))
    scope = base["scope"]["scope_id"] if base else None
    sc = next((s for s in data.scopes(req["case_id"]) if s["scope_id"] == scope), None)
    ad = data.ad(ad_id) if ad_id else None
    element = (creative or {}).get("element") or "single creative element"
    change = (creative or {}).get("proposed_change") or f"{ad_id} with one element changed"
    held = [f"{sc['region']} {sc['audience']} audience on {sc['platform']} {sc['channel']} ({sc['os']})" if sc
            else "the same eligible audience and placement"]
    if ad:
        if "copy" not in element and "line" not in element and "headline" not in element:
            held.append(f"copy “{ad['ad_copy'][:70]}{'…' if len(ad['ad_copy']) > 70 else ''}”")
        held.append(f"CTA “{ad['cta']}”")
    held += ["offer and destination", "qualifying-outcome definition", "spend per arm", "delivery dates",
             "random assignment"]
    sec = req["secondary_metric"].replace("_", " ")
    t = {"status": "proposed", "comparison_id": None, "scope": {"scope_id": scope} if scope else None,
         "arms": [f"A: {ad_id} as it runs today", f"B: the same ad with one change. {change}"],
         "varied": [f"{element} only (today: {cr_state(cells, ad_id, element)})"],
         "held_fixed": held,
         "decision_rule": (f"Split the eligible audience at random. Once both arms settle, switch to B only if its "
                           f"{req['objective'].replace('_', ' ')} beats A on {req['success_event'].replace('_', ' ')} and "
                           f"{sec} stays {req['secondary_operator']} {req['secondary_limit_pct']}%. Keep A if the "
                           f"difference is within noise or either result is still pending. Today's allocation does not "
                           f"depend on this test.")}
    if design:  # the agent's validated design; costs and dates below still come from the records
        t.update(arms=[f"A: {design['arm_a']}", f"B: {design['arm_b']}"], varied=[design["varied"]],
                 held_fixed=list(design["held_fixed"]), decision_rule=design["decision_rule"],
                 scope={"scope_id": design["scope_id"]})
    else:  # never list the varied element as held fixed
        words = [w for w in ("CTA", "copy") if w.lower() in element.lower() or (w == "copy" and "line" in element.lower())]
        t["held_fixed"] = [h for h in t["held_fixed"] if not any(h.lower().startswith(w.lower()) for w in words)]
    if "test_min_per_arm" in rules_:
        cost = 2 * rules_["test_min_per_arm"] + rules_.get("test_fee", 0)
        t.update(estimated_cost_usd=_n(cost), available_for_test_usd=_n(left), fits_budget=cost <= left)
    slots = quoted_slots(req)
    if slots:
        deadline = rules.result_deadline(req["question"], int(req["as_of"][:4]))
        for s in slots:
            s["fits_budget"] = s["cost"] <= left
            s["fits_deadline"] = (s["result_date"] <= deadline) if deadline and s["result_date"] else None
            s["feasible"] = s["enough_audience"] and s["fits_budget"] and s["fits_deadline"] is not False
        ok = [s for s in slots if s["feasible"]]
        pick = max(ok, key=lambda s: s["need"]) if ok else min(slots, key=lambda s: s["cost"])
        t.update(estimated_cost_usd=_n(pick["cost"]), available_for_test_usd=_n(left), fits_budget=pick["fits_budget"],
                 sample_size_per_arm=pick["need"], available_per_arm=pick["avail"], start_date=pick["start"],
                 delivery_days=pick["delivery_days"], review_days=pick["review_days"],
                 result_date=pick["result_date"], slot=pick["slot"], source_id=pick["limit_id"])
        if deadline:
            t["fits_deadline"] = pick["fits_deadline"]
            t["result_needed_by"] = deadline
        if len(slots) > 1:
            t["slot_options"] = [{k: s[k] for k in ("slot", "cost", "need", "avail", "per_day", "result_date",
                                                    "enough_audience", "fits_budget", "fits_deadline")} for s in slots]
        if not ok:
            t["decision_rule"] += (" Not feasible as quoted: " + ("more eligible audience per arm" if not pick["enough_audience"]
                                   else "more budget" if not pick["fits_budget"] else "a later result date or faster delivery")
                                   + " would make it possible.")
    return t


def quoted_slots(req):
    out = []
    for s in data.scopes(req["case_id"]):
        for l in data.limits(s["scope_id"]):
            if l["effective_on"] <= req["as_of"] and not engine.superseded(l) and "too late" not in l["reason"]:
                for sl in rules.test_slots(l["reason"], int(req["as_of"][:4])):
                    sl["limit_id"] = l["limit_id"]
                    if not any(o["slot"] == sl["slot"] and o["cost"] == sl["cost"] for o in out):
                        out.append(sl)
    return out


def build(req, decisions=None):
    """One plan. `decisions` are the agent's validated choices; without them the rules decide."""
    import creative as cr_mod
    cells = engine.analyse(req)
    cr_mod.review(req, cells)
    allocs, left = engine.allocate(req, cells)
    r = req["_rules"]
    elig = {s["scope_id"] for s in data.scopes(req["case_id"]) if s["eligible"] in (1, "1")}
    metrics = [public(c) for c in cells if c["scope"]["scope_id"] in elig]
    for m in metrics:
        m["spend_usd"] = _n(m["spend_usd"])
        if m["qualifying_outcomes"] is not None:
            m["qualifying_outcomes"] = _n(m["qualifying_outcomes"])
    for c in cells:
        b = c.get("_block")
        m = b and next((x for x in metrics if x["ad_variant_id"] == c["ad_variant_id"] and x["scope"] == c["scope"]), None)
        if m:
            m["projection"] = {**b, "status": "projected"}
            if "projected_net_value" in b:
                m["primary"] = {**m["primary"], "value": b["projected_net_value"], "status": "projected"}
    comps, test_refs = analysed_tests(req, cells)
    if comps and (decisions or {}).get("test_conclusion"):
        comps[0]["finding"] += " " + decisions["test_conclusion"]
    creative = cr_mod.fallback(req, cells, allocs)
    # The agent may add a test the rules missed; it may not drop one the request explicitly asks for.
    wants = wants_test(req) or bool(decisions and decisions["propose_test"])
    if wants and not creative:  # every proposed test names a concrete change
        creative = cr_mod.fallback(req, cells, allocs, force=True)
    if decisions and decisions.get("creative") and wants:
        creative = [cr_mod.with_source(req, cells, dict(decisions["creative"]))]
    elif not wants:
        keep = (decisions or {}).get("creative")
        creative = [cr_mod.with_source(req, cells, dict(keep))] if keep and asks_keep(req) else []
    for c in cells:
        g = c.get("_gate")
        if g:
            m = next((x for x in metrics if x["ad_variant_id"] == c["ad_variant_id"] and x["scope"] == c["scope"]), None)
            if m is not None:
                m["creative_requirement"] = {"limit_id": (c["_limit"] or {}).get("limit_id"), "complies": g["complies"],
                                             "evidence": clip(g["evidence"], 240)}
    fz = r.get("followup_if_zero")
    zero = fz and any(c["ad_variant_id"] == fz and c["qualifying_outcomes"] == 0 and c["scope"]["scope_id"] in elig
                      for c in cells)
    if fz and not zero:
        creative = []
    if fz and zero:
        zc = [c for c in cells if c["ad_variant_id"] == fz and c["qualifying_outcomes"] == 0]
        creative = cr_mod.fallback(req, zc, [{"_cell": zc[0], "ad_variant_id": fz}]) or creative
        for cr in creative:
            cr["reason"] = (f"{fz} has a settled count of zero qualifying outcomes at the cutoff, which the account note "
                            f"sets as the trigger for a follow-up creative test. " + cr.get("reason", ""))
        base = [{"ad_variant_id": fz, "scope": next(c["scope"] for c in cells if c["ad_variant_id"] == fz
                                                  and c["qualifying_outcomes"] == 0)}]
        comps.append(proposed_test(req, base, left, r, cells, creative[0] if creative else None,
                                   (decisions or {}).get("test")))
    elif not fz and wants and (allocs or cells):
        comps.append(proposed_test(req, allocs, left, r, cells, creative[0] if creative else None,
                                   (decisions or {}).get("test")))
    refs = [{"source_id": req["case_id"], "detail": f"{req['objective']} on {req['success_event']}; budget "
             f"{money(float(req['budget_usd']))}; {req['secondary_metric']} {req['secondary_operator']} "
             f"{req['secondary_limit_pct']}%; evidence cutoff {req['as_of']}"}]
    b = data.brief(req["campaign_id"])
    if b["path"]:
        refs.append({"source_id": b["path"], "detail": "Campaign brief: goal, audience, qualifying outcome"})
    seen = {req["case_id"], b["path"]}

    def add(sid, detail):
        if sid and sid not in seen:
            seen.add(sid)
            refs.append({"source_id": sid, "detail": detail})

    for a in allocs:
        c = a["_cell"]
        s = c["_scope"]
        add(s["scope_id"], f"Eligible {s['region']} {s['channel']} placement, spend cap "
            f"{money(float(s['max_spend_usd'])) if s['max_spend_usd'] is not None else 'none'}")
        if c["_limit"]:
            add(c["_limit"]["limit_id"], f"{a['ad_variant_id']} limit {money(float(c['_limit']['max_spend_usd']))} "
                f"effective {c['_limit']['effective_on']}: {clip(c['_limit']['reason'], 140)}")
        for dl in c["_dels"]:
            add(dl, f"{a['ad_variant_id']} delivery in {s['region']}, spend {money(c['spend_usd'])}")
    for s in data.scopes(req["case_id"]):
        if s["scope_id"] in elig:
            add(s["scope_id"], f"Eligible {s['region']} {s['channel']} placement, spend cap "
                f"{money(float(s['max_spend_usd'])) if s['max_spend_usd'] is not None else 'none'}")
    for c in cells:
        if c["scope"]["scope_id"] not in elig:
            continue
        funded = any(x["_cell"] is c for x in allocs)
        rival = not funded and c["primary"]["value"] is not None and any(
            x["_cell"]["scope"] == c["scope"] and engine.rank_key(c, req["objective"]) < engine.rank_key(x["_cell"], req["objective"])
            for x in allocs)
        a = data.ad(c["ad_variant_id"])
        if c.get("_gate") or (c["_limit"] is not None and not float(c["_limit"]["max_spend_usd"] or 0)):
            add(c["ad_variant_id"], f"{a['brand']} ad copy, CTA “{a['cta']}”, and linked creative {a['media_path'] or '(caption only)'}")
        if c["_limit"]:
            add(c["_limit"]["limit_id"], f"{c['ad_variant_id']} limit {money(float(c['_limit']['max_spend_usd'] or 0))} "
                f"effective {c['_limit']['effective_on']}: {clip(c['_limit']['reason'], 140)}")
        for dl in (c["_dels"] if funded or rival else []):
            d = next(x for x in data.deliveries(c["scope"]["scope_id"]) if x["delivery_id"] == dl)
            add(dl, f"{c['ad_variant_id']} ran in {c['_scope']['region']} on {d['delivery_date']}: {money(d['spend_usd'])} spent, "
                f"{d['impressions']:,} impressions, {d['clicks']:,} clicks")
        for rid in c["_refs"]:
            kind = "Qualifying outcome" if rid.startswith("outcome") else "Secondary metric"
            add(rid, f"{kind} report for {c['ad_variant_id']} in {c['scope']['scope_id']}")
    for c in comps:
        if c.get("source_id"):
            add(c["source_id"], f"Signed test quote: {c.get('slot')} at {money(c['estimated_cost_usd'])}, result {c.get('result_date')}")
    for rid in test_refs:
        add(rid, "Completed A/B comparison arm results" if rid.startswith("ab-test") else "A/B arm report")
    for cr in creative:
        if cr.get("source_id"):
            add(cr["source_id"], f"Creative detail behind the {cr.get('element')} recommendation: {cr.get('reference')}")
        if cr.get("ad_variant_id"):
            add(cr["ad_variant_id"], "Ad copy, CTA and media inspected")
    ref_note = reference_note(req)
    if ref_note:
        add(r["reference_delivery"], ref_note)
    return {
        "case_id": req["case_id"],
        "allocations_json": [{k: v for k, v in a.items() if not k.startswith("_")} for a in allocs],
        "unallocated_budget_usd": _n(left),
        "decision_metrics_json": metrics,
        "creative_recommendations_json": creative,
        "comparisons_json": comps,
        "evidence_refs_json": refs,
        "rationale": ((decisions or {}).get("rationale") or rationale(req, cells, allocs, left, elig)) + (" " + ref_note if ref_note and not (decisions or {}).get("rationale") else "") + (
            (f" {fz} has a settled count of zero qualifying outcomes, so the account note's condition is met and a "
             f"follow-up creative test is proposed." if zero else
             f" {fz} has no settled zero count at the cutoff, so the account note's condition for a follow-up "
             f"creative test is not met.") if fz else ""),
        "_cells": cells,
    }


def rationale(req, cells, allocs, left, elig):
    lim = f"{req['secondary_metric'].replace('_', ' ')} {req['secondary_operator']} {req['secondary_limit_pct']}%"
    out = []
    for a in allocs:
        c = a["_cell"]
        p, s = c["primary"], c["secondary"]
        pv = money(p["value"]) if p["unit"] == "USD" and p["value"] is not None else _n(p["value"])
        b = c.get("_block")
        if b:
            bit = (f"Book the full {money(b['price_usd'])} {a['ad_variant_id']} block in {c['_scope']['region']}: "
                   f"floor({_n(b['price_usd'])} / {money(c['spend_usd'])} historical spend x {_n(c['qualifying_outcomes'])} "
                   f"outcomes) = {b['projected_outcomes']} projected outcomes")
            if "projected_net_value" in b:
                bit += (f", x ({money(b['contribution_per_outcome'])} contribution - {money(b['incentive_per_outcome'])} "
                        f"incentive) - {money(b['price_usd'])} = {money(b['projected_net_value'])} projected net value")
        else:
            bit = f"Fund {a['ad_variant_id']} in {c['_scope']['region']} with {money(a['allocation_usd'])}: {p['name'].replace('_', ' ')} {pv}"
        out.append(bit + f", {s['name'].replace('_', ' ')} {_n(s['value'])}% within the limit.")
    if re.search(r"Explain which breakdown matters", req["question"]) and allocs:
        funded = allocs[0]["_cell"]["_scope"]
        other = next((s for s in data.scopes(req["case_id"]) if str(s["eligible"]) != "1"), None)
        if other:
            dims = [f"{k} ({funded[k]} vs {other[k]})" for k in ("region", "device", "os", "platform", "channel", "language",
                                                                 "audience", "age_band") if funded[k] != other[k]]
            # Say "cheaper elsewhere" only when an ineligible result actually beats the funded one.
            by_ad = {}
            for d in data.deliveries(other["scope_id"]):
                if d["delivery_date"] <= req["as_of"]:
                    by_ad.setdefault(d["ad_id"], []).append(d)
            costs = [engine.cell(req, ad, other, ds)["primary"]["value"] for ad, ds in by_ad.items()]
            mine = allocs[0]["_cell"]["primary"]["value"]
            cheaper = req["objective"] == "cost_per_outcome" and mine is not None and any(v is not None and v < mine for v in costs)
            out.append("The breakdown that matters is " + ", ".join(dims[:3]) + ": only the funded delivery's placement is "
                       + ("eligible, so a cheaper result elsewhere cannot be bought." if cheaper else
                          "eligible, and nothing in the other placement beats the funded result.") if dims else "")
    bp = req["_rules"].get("booking_plan")
    if bp:
        out = [f"Book {' and '.join(bp['options'])}: " + ", ".join(
            f"{money(a['allocation_usd'])} on {a['ad_variant_id']} in {a['_cell']['_scope']['region']}" for a in allocs)
            + f". The fixed plan projects {bp['planned_outcomes']} outcomes and {bp['planned_secondary']} "
              f"({bp['planned_secondary_pct']}%) on the limited metric, within the limit. Options are booked whole."]
    skipped = []
    for c in cells:
        if c["scope"]["scope_id"] not in elig or any(a["_cell"] is c for a in allocs):
            continue
        s = c["secondary"]
        if s["meets_limit"] is False:
            skipped.append(f"{c['ad_variant_id']} in {c['_scope']['region']} misses the limit at {_n(s['value'])}%")
        elif s["status"] == "pending" or c["primary"]["status"] == "pending":
            skipped.append(f"{c['ad_variant_id']} in {c['_scope']['region']} is still pending at the cutoff")
        elif c.get("_gate") and not c["_gate"]["complies"]:
            skipped.append(f"{c['ad_variant_id']} in {c['_scope']['region']} does not meet the placement requirement "
                           f"({clip(c['_gate']['evidence'], 150)})")
        elif c["_limit"] is not None and not float(c["_limit"]["max_spend_usd"] or 0):
            skipped.append(f"{c['ad_variant_id']} in {c['_scope']['region']} has a $0 ad limit")
    for c in cells:
        b = c.get("_block")
        if b and "projected_net_value" in b and not any(a["_cell"] is c for a in allocs):
            skipped.append(f"{c['ad_variant_id']} block: floor({_n(b['price_usd'])} / {money(c['spend_usd'])} x "
                           f"{_n(c['qualifying_outcomes'])}) = {b['projected_outcomes']} orders x ({money(b['contribution_per_outcome'])} - "
                           f"{money(b['incentive_per_outcome'])}) - {money(b['price_usd'])} = {money(b['projected_net_value'])}, not positive")
    if skipped:
        out.append("Not funded: " + "; ".join(skipped[:5]) + ".")
    blocks = [c for c in cells if (c.get("_block") or {}).get("projected_net_value") is not None]
    if not allocs and blocks and all(c["_block"]["projected_net_value"] <= 0 for c in blocks):
        out.insert(0, "Neither full-budget reservation pays back its media cost after the per-order incentive, so "
                   "the request's rule leaves the budget unallocated.")
    elif not allocs:
        out.insert(0, "No ad passes every check (eligible scope, settled primary result, "
                   f"{lim}, ad limit and placement requirement), so the budget stays unallocated.")
    if left:
        out.append(f"{money(left)} stays unallocated because no further eligible, limit-passing room exists at the cutoff.")
    return " ".join(out)


def reference_note(req):
    did = req["_rules"].get("reference_delivery")
    if not did:
        return None
    d = next((x for x in data.table("delivery_report") if x["delivery_id"] == did), None)
    if d is None:
        return None
    s = next((x for x in data.table("case_scopes") if x["scope_id"] == d["scope_id"]), None)
    a = data.ad(d["ad_id"])
    outs = [o for o in data.outcomes(did) if o["reported_on"] <= req["as_of"]]
    defs = "; ".join(sorted({o["measurement_definition"] for o in outs if o["measurement_definition"]}))[:160]
    if a and a["ad_source"] != "campaign":
        return (f"{did} is a peer {a['brand']} ad ({d['ad_id']}) in {s['region'] if s else 'another market'}; its results "
                f"use the peer's own goal and window" + (f" ({defs})" if defs else "") +
                ", so it is an idea source, not a benchmark for this client's qualifying outcome.")
    if s and str(s["eligible"]) != "1":
        ok = next((x for x in data.scopes(req["case_id"]) if str(x["eligible"]) == "1"), None)
        diff = [f"{k} {s[k]} vs {ok[k]}" for k in ("country", "region", "audience", "platform", "channel", "device", "os",
                                                    "language", "age_band") if ok and s[k] != ok[k]]
        return (f"{did} ({d['ad_id']}, {s['scope_id']}) looks stronger but ran in a scope that is not eligible for this "
                f"request" + (f" ({'; '.join(diff)})" if diff else "") +
                ", so it cannot be booked and does not drive the allocation.")
    return f"{did} is an eligible delivery of {d['ad_id']} and is included in the metrics above."
