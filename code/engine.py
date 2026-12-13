"""Deterministic plan core: metrics per (ad, scope) at the cutoff, limit checks, allocation."""
import math

import data
import rules

SKIP_DEF = ("placeholder", "operational dashboard")  # exports that never replace a signed count
PENDING_DEF = ("still open",)


def _f(x):
    return None if x in (None, "") else float(x)


def visible(r, as_of):
    return (r.get("reported_on") or "") <= as_of


def latest(reports, as_of):
    vis = [r for r in reports if visible(r, as_of)]
    return max(vis, key=lambda r: (r["reported_on"], r["report_id"]), default=None)


def outcome_of(d, event, as_of):
    """(count, status, report) for the qualifying event on one delivery."""
    reps = [r for r in data.outcomes(d["delivery_id"]) if r["event"] == event
            and not any(s in (r["measurement_definition"] or "").lower() for s in SKIP_DEF)]
    r = latest(reps, as_of)
    if r is None:
        return None, "unavailable", None
    if r["count"] in (None, "") or (r["settles_on"] and r["settles_on"] > as_of) or \
            any(s in (r["measurement_definition"] or "").lower() for s in PENDING_DEF):
        return None, "pending", r
    return float(r["count"]), "confirmed", r


def secondary_of(d, metric, as_of):
    reps = [r for r in data.secondaries(d["delivery_id"]) if r["metric"] == metric]
    r = latest(reps, as_of)
    if r is None:
        return None, None, "unavailable", None
    if r["numerator"] in (None, "") or (r["settles_on"] and r["settles_on"] > as_of):
        return None, _f(r["denominator"]), "pending", r
    return float(r["numerator"]), _f(r["denominator"]), "confirmed", r


def meets(value, op, limit):
    if value is None:
        return None
    return value <= limit if op == "<=" else value >= limit


def cell(req, ad_id, scope, dels):
    as_of = req["as_of"]
    spend = sum(_f(d["spend_usd"]) or 0 for d in dels)
    outs, sts, refs = 0.0, [], []
    num = den = 0.0
    ssts = []
    for d in dels:
        c, st, r = outcome_of(d, req["success_event"], as_of)
        sts.append(st)
        if r:
            refs.append(r["report_id"])
        if c is not None:
            outs += c
        n, dn, sst, sr = secondary_of(d, req["secondary_metric"], as_of)
        ssts.append(sst)
        if sr:
            refs.append(sr["report_id"])
        if n is not None and dn:
            num += n
            den += dn
    pst = "confirmed" if sts and all(s == "confirmed" for s in sts) else (
        "pending" if "pending" in sts else "unavailable")
    sst = "confirmed" if ssts and all(s == "confirmed" for s in ssts) else (
        "pending" if "pending" in ssts else "unavailable")
    obj = req["objective"]
    all_confirmed = pst == "confirmed"
    if pst != "confirmed":
        pval = None
    elif obj == "max_confirmed_outcomes":
        pval = outs
    elif obj == "net_value":
        v = (req.get("_rules", {}).get("unit_value") or {}).get(ad_id, _f(req.get("outcome_value_usd")))
        pval = round(outs * v - spend, 2) if v is not None else None
    else:
        pval = round(spend / outs, 2) if outs else None
        if not outs:
            pst = "unavailable"
    sval = round(100 * num / den, 2) if sst == "confirmed" and den else None
    if sst == "confirmed" and not den:
        sst = "unavailable"
    lim = _f(req["secondary_limit_pct"])
    unit = {"cost_per_outcome": "USD", "net_value": "USD"}.get(obj, "count")
    return {
        "ad_variant_id": ad_id, "scope": {"scope_id": scope["scope_id"]},
        "spend_usd": spend, "qualifying_outcomes": outs if all_confirmed else None,
        "primary": {"name": obj, "value": pval, "unit": unit, "status": pst},
        "secondary": {"name": req["secondary_metric"], "value": sval, "unit": "percent", "status": sst,
                      "operator": req["secondary_operator"], "limit": lim,
                      "meets_limit": meets(sval, req["secondary_operator"], lim)},
        "_dels": [d["delivery_id"] for d in dels], "_refs": refs,
    }


def ad_cap(scope_id, ad_id, as_of):
    ls = [l for l in data.limits(scope_id) if l["ad_id"] == ad_id
          and (l["effective_on"] or "") <= as_of and (l["reported_on"] or "") <= as_of
          and "not approved for the current booking" not in (l["reason"] or "").lower()]
    firm = [l for l in ls if not superseded(l)]
    return max(firm or ls, key=lambda l: (l["effective_on"], l["reported_on"], l["limit_id"]), default=None)


DRAFT = ("superseded", "preliminary", "provisional", "earlier", "initial", "first quote", "mock-up initially",
         "working draft", "unsigned version", "assumed")


def superseded(l):
    head = (l["reason"] or "").lower()[:60]
    return any(w in head for w in DRAFT)


def analyse(req):
    req["_rules"] = rules.parse(req)
    as_of = req["as_of"]
    cells = []
    for s in data.scopes(req["case_id"]):
        by_ad = {}
        for d in data.deliveries(s["scope_id"]):
            if d["delivery_date"] <= as_of:
                by_ad.setdefault(d["ad_id"], []).append(d)
        for ad_id, dels in by_ad.items():
            c = cell(req, ad_id, s, dels)
            c["_scope"] = s
            c["_limit"] = ad_cap(s["scope_id"], ad_id, as_of)
            c["_request_requirement"] = req["_rules"].get("creative_requirement")
            open_audit(req, c, dels)
            if req["_rules"].get("block"):
                block(req, c)
            cells.append(c)
    return cells


def open_audit(req, c, dels):
    """Bound a still-open audit: every unresolved item counts against the limit in the worst case."""
    a = req["_rules"].get("open_audit")
    if not a or c["secondary"]["status"] != "pending":
        return
    _, den, _, _ = secondary_of(dels[0], req["secondary_metric"], req["as_of"])
    if den == a["cohort"]:
        c["secondary"].update(value=a["worst_pct"], status="projected", basis="worst case of the open audit",
                              best_case=a["best_pct"], worst_case=a["worst_pct"],
                              meets_limit=meets(a["worst_pct"], c["secondary"]["operator"], c["secondary"]["limit"]))


def choose_options(req, cells):
    """Best valid set of fixed booking options: whole options only, inside caps, budget and the combined limit."""
    import itertools
    r, budget = req["_rules"], _f(req["budget_usd"]) or 0
    by = {(c["ad_variant_id"], c["_scope"]["region"]): c for c in cells if c["_scope"]["eligible"] in (1, "1")}
    opts = r["booking_options"]
    singles = [o for o in opts if not o["exclusive"]]
    sets = [list(s) for n in range(1, len(singles) + 1) for s in itertools.combinations(singles, n)]
    sets += [[o] for o in opts if o["exclusive"]]
    best = None
    for s in sets:
        legs = [l for o in s for l in o["legs"]]
        ok = sum(l["usd"] for l in legs) <= budget
        for l in legs:
            c = by.get((l["ad_id"], l["region"]))
            caps = [] if c is None else [x for x in (_f(c["_scope"]["max_spend_usd"]),
                                                     _f((c["_limit"] or {}).get("max_spend_usd"))) if x is not None]
            ok = ok and c is not None and all(l["usd"] <= x for x in caps)
            if "market_limit_pct" in r:
                ok = ok and 100 * l["bad"] / l["base"] <= r["market_limit_pct"]
        bad, base = sum(l["bad"] for l in legs), sum(l["base"] for l in legs)
        rate = 100 * bad / base
        ok = ok and meets(rate, req["secondary_operator"], _f(req["secondary_limit_pct"]))
        key = (sum(l["outcomes"] for l in legs), -sum(l["usd"] for l in legs))
        if ok and (best is None or key > best[0]):
            best = (key, s, legs, bad, base, rate)
    if best is None:
        return [], round(budget, 2), None
    _, s, legs, bad, base, rate = best
    allocs = [{"ad_variant_id": l["ad_id"], "scope": by[(l["ad_id"], l["region"])]["scope"], "allocation_usd": int(l["usd"]),
               "_cell": by[(l["ad_id"], l["region"])]} for l in legs]
    plan = {"options": [o["name"] for o in s], "planned_outcomes": best[0][0], "planned_secondary": f"{bad}/{base}",
            "planned_secondary_pct": round(rate, 2)}
    return allocs, round(budget - sum(l["usd"] for l in legs), 2), plan


def block(req, c):
    """Project a full signed block: floor(price / historical spend * historical outcomes)."""
    lim = c["_limit"]
    price = _f(lim["max_spend_usd"]) if lim else None
    if not price or not c["spend_usd"] or c["qualifying_outcomes"] is None:
        c["_block"] = None
        return
    proj = math.floor(price / c["spend_usd"] * c["qualifying_outcomes"] + 1e-9)
    b = {"price_usd": price, "projected_outcomes": proj}
    unit = rules.limit_contribution(lim)
    if req["objective"] == "net_value" and unit is not None:
        inc = _f(req.get("incentive_cost_usd")) or 0.0
        b.update(contribution_per_outcome=unit, incentive_per_outcome=inc,
                 projected_net_value=round(proj * (unit - inc) - price, 2))
    c["_block"] = b


def rank_key(c, obj):
    v = c["primary"]["value"]
    if obj == "cost_per_outcome":
        return v
    if obj == "max_confirmed_outcomes":
        return -(v / c["spend_usd"]) if c["spend_usd"] else 0
    return -(v / c["spend_usd"]) if c["spend_usd"] else 0


def fundable(req, c):
    r = req["_rules"]
    return (c["_scope"]["eligible"] in (1, "1") and c["primary"]["status"] == "confirmed"
            and (c["primary"]["value"] is not None or c.get("_block"))
            and c["secondary"]["meets_limit"] is True
            and (c.get("_gate") or {}).get("complies", True)
            and (c["qualifying_outcomes"] or 0) >= r.get("min_outcomes", 0))


def allocate(req, cells):
    budget = _f(req["budget_usd"]) or 0
    r = req["_rules"]
    obj = req["objective"]
    if r.get("booking_options"):
        allocs, left, r["booking_plan"] = choose_options(req, cells)
        return allocs, left
    ok = [c for c in cells if fundable(req, c)]
    if r.get("block"):
        opts = [c for c in ok if c.get("_block") and c["_block"]["price_usd"] <= budget]
        score = (lambda c: c["_block"].get("projected_net_value")) if obj == "net_value" else \
            (lambda c: c["_block"]["projected_outcomes"])
        opts = [c for c in opts if score(c) is not None and (obj != "net_value" or score(c) > 0)]
        if not opts:
            return [], round(budget, 2)
        best = max(opts, key=score)
        p = best["_block"]["price_usd"]
        p = int(p) if p == int(p) else p
        return [{"ad_variant_id": best["ad_variant_id"], "scope": best["scope"], "allocation_usd": p,
                 "_cell": best}], round(budget - p, 2)
    left = budget
    ok = [c for c in ok if c["primary"]["value"] is not None]
    ok.sort(key=lambda c: rank_key(c, obj))
    shared = r.get("shared_cap")
    shared_left = shared["usd"] if shared else None
    room, allocs = {}, []
    for c in ok:
        sid = c["scope"]["scope_id"]
        if sid not in room:
            cap = _f(c["_scope"]["max_spend_usd"])
            room[sid] = float("inf") if cap is None else cap
        cap = min(room[sid], left)
        if c["_limit"] is not None:
            cap = min(cap, _f(c["_limit"]["max_spend_usd"]) or 0)
        in_shared = shared and c["ad_variant_id"] in shared["ads"]
        if in_shared:
            cap = min(cap, shared_left)
        cap = int(cap) if cap == int(cap) else round(cap, 2)
        if cap <= 0:
            continue
        room[sid] -= cap
        if in_shared:
            shared_left -= cap
        allocs.append({"ad_variant_id": c["ad_variant_id"], "scope": {"scope_id": sid}, "allocation_usd": cap,
                       "_cell": c})
        left -= cap
    return allocs, round(left, 2)
