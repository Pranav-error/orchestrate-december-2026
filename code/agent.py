"""The campaign agent: a bounded tool-use loop.

The model chooses which tools to call, decides whether the request needs a proposed test, designs that test, recommends a
creative change, judges what a completed test supports, and writes the rationale. Funding stays with the engine and the
placement checks. A plan that fails validation goes back with the reasons, up to twice; a part that still fails falls back
to the deterministic version and the trace says so.
"""
import json
import re

import anthropic

import data
import llm
import plan
import rules
from text_checks import funding_claims, coverage_gaps

MODEL = "claude-haiku-5-5"  # Anthropic path; the OpenAI model is llm.OPENAI_MODELS["agent"]
MAX_TURNS = 10
SYSTEM = """You are a media-planning agent for a marketing agency. For one client request you explain the funding plan,
decide whether a follow-up A/B test is needed, and recommend a creative change.

Work from tool results only. The engine already computed allocations from eligibility, scope caps, ad limits, shared
caps, the evidence cutoff and the client's secondary limit: you cannot change amounts. Your decisions:
1. Call query_performance first. Call get_brief, get_completed_tests or inspect_creative only when the request or the
   results make them relevant (a creative question, a placement requirement, a completed comparison, a peer ad).
2. Funding is decided by the engine and the signed placement checks. If you see a creative risk, name it in the
   rationale or the creative recommendation; you cannot remove an ad.
3. propose_test: true only if the request asks for a test, a creative edit, an idea or a comparison to run later.
   Waiting for a pending report, or comparing results that already exist, is not a new test.
4. creative: when proposing a test or the request asks for a creative idea, give one single-element change to an ad that
   can run in an eligible market (or a new idea with a null ad). Its reference must quote that ad's own timestamp, image
   detail, copy or CTA exactly as a tool returned it (a peer idea quotes the peer ad).
   test: when propose_test is true, design it. Pick the eligible scope_id it runs in. arm_a is what runs now, arm_b is the
   same ad with the one change, both concrete enough to build. varied is that one change. held_fixed lists what stays the
   same and never the thing that varies. decision_rule names the result and the limit that would make the client switch.
   The test must do what the request asks it to do, on the ad the request means ("the second variant" is the second one
   named; in an A/B report review "the proposed edit" is the change that test tried). arm_a must be something that is
   allowed to run: a required crop or wording applies to both arms. Never propose an opening that viewers already see
   first (check current_opening and seconds_played). A peer's ad is never the client's current creative.
   If the request asks what to keep, show or preserve, use creative for that even without a test.
   If a completed test left its question open (mixed assignment, an excluded delivery, or several things changed at once),
   make the new test isolate that question. Treat drafted_test_idea as a starting point, not an answer.
5. test_conclusion: when query_performance lists completed_test_ids, call get_completed_tests and say in at most 60
   words what the test supports and what it does not. Use the assignment audit: results are only as good as the
   assignment, and a delivery outside the assigned placement earns no credit. When excluded_deliveries is not empty or the audit reports
   mixed, unlinked or invited subjects, the edit's effect is inconclusive: say so in the rationale too, and name the design
   fault to fix (for example one clean, deduplicated assignment list). Credit a single element only if it is
   the only thing that differed; otherwise credit the full ads as tested. Null when there is no completed test.
6. rationale: at most 90 words. Answer every part of the client's question first, then the reason. Name every funded ad with its
   exact dollar amount. Use only numbers from tool results or simple arithmetic on them. The engine's limit checks
   (operators, cutoff, eligibility) are final: explain them, never re-interpret them. The engine's allocation IS the
   recommendation: state it plainly; if the request suggests another reading, say why the engine's reading holds.
   Never hedge or leave the decision open. Never invent records. When the request compares
   fixed options, give the calculation for each one. When it asks where a result could be repeated, name only eligible
   markets for a booking, and say that another market needs approval first.
Timing: judge it only against a result or review date stated in the request. If none is stated, say so; the decision
deadline is not a result deadline. report_history shows superseded and dashboard counts: name the one that counts and why.
Write every text field for the client, in plain words, never field names such as cost_per_outcome. Name the result the
client counts exactly as the request does: a demo is a demo and a download is a download; say "order" only when the
request counts orders. Never mention the engine, tools, scope IDs or field names. Give the real reason for a choice
(cheaper per result, the cap was reached, the report is still pending, the limit was missed), never "because it was
allocated". Show money and rates normally. Do not call a small difference an improvement: when get_completed_tests marks
a difference as within noise, say the test does not show a difference on that measure.
If submit_plan is rejected, fix only what it lists and call it again.
Finish by calling submit_plan exactly once."""

TOOLS = [
    {"name": "query_performance", "strict": True,
     "description": "Per ad and placement at the cutoff: spend, qualifying outcomes, primary metric, secondary metric "
                    "and limit check, scope cap, ad limit and its note, creative-requirement verdict, plus the "
                    "engine's allocation and the request's parsed constraints.",
     "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
    {"name": "get_brief", "strict": True,
     "description": "The client's campaign brief: goal, audience, qualifying outcome, budget and deadline.",
     "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
    {"name": "get_completed_tests", "strict": True,
     "description": "Completed A/B comparisons visible at the cutoff, arm by arm, with what changed and what was held.",
     "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
    {"name": "inspect_creative", "strict": True,
     "description": "One ad's copy, CTA, media notes (video scenes with timestamps or the image detail), video "
                    "segment engagement, placement requirement and verdict, and a drafted single-element test idea. "
                    "Also works for peer ads.",
     "input_schema": {"type": "object", "properties": {"ad_variant_id": {"type": "string"}},
                      "required": ["ad_variant_id"], "additionalProperties": False}},
    {"name": "submit_plan", "strict": True,
     "description": "Final decisions for this request. Call once.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "required": ["propose_test", "creative", "test", "test_conclusion", "rationale"],
                      "properties": {
                          "propose_test": {"type": "boolean"},
                          "creative": {"anyOf": [{"type": "null"}, {
                              "type": "object", "additionalProperties": False,
                              "required": ["ad_variant_id", "element", "reference", "proposed_change", "reason"],
                              "properties": {"ad_variant_id": {"type": ["string", "null"]}, "element": {"type": "string"},
                                             "reference": {"type": "string"}, "proposed_change": {"type": "string"},
                                             "reason": {"type": "string"}}}]},
                          "test": {"anyOf": [{"type": "null"}, {
                              "type": "object", "additionalProperties": False,
                              "required": ["scope_id", "arm_a", "arm_b", "varied", "held_fixed", "decision_rule"],
                              "properties": {"scope_id": {"type": "string"}, "arm_a": {"type": "string"},
                                             "arm_b": {"type": "string"}, "varied": {"type": "string"},
                                             "held_fixed": {"type": "array", "items": {"type": "string"}},
                                             "decision_rule": {"type": "string"}}}]},
                          "test_conclusion": {"anyOf": [{"type": "null"}, {"type": "string"}]},
                          "rationale": {"type": "string"}}}},
]


def _cell_row(c):
    p, s = c["primary"], c["secondary"]
    row = {"ad": c["ad_variant_id"], "scope": c["scope"]["scope_id"], "region": c["_scope"]["region"],
           "eligible": str(c["_scope"]["eligible"]) == "1", "spend_usd": plan._n(c["spend_usd"]),
           "qualifying_outcomes": c["qualifying_outcomes"] and plan._n(c["qualifying_outcomes"]),
           "primary": f"{p['name']} {p['value']} ({p['status']})",
           "secondary": f"{s['name']} {s['value']}% ({s['status']}), {s['operator']} {plan._n(s['limit'])}% -> "
                        f"{ {True: 'meets', False: 'fails', None: 'unknown'}[s['meets_limit']] }",
           "scope_cap_usd": c["_scope"]["max_spend_usd"]}
    if "worst_case" in s:
        row["open_audit"] = {"best_case_pct": s["best_case"], "worst_case_pct": s["worst_case"]}
    if c["_limit"]:
        row["ad_limit"] = f"${plan._n(float(c['_limit']['max_spend_usd'] or 0))} ({c['_limit']['limit_id']}): " \
                          f"{c['_limit']['reason']}"
    if c.get("_gate"):
        row["creative_requirement"] = f"{'complies' if c['_gate']['complies'] else 'FAILS'}: {plan.clip(c['_gate']['evidence'], 160)}"
    if c.get("_block"):
        row["block_projection"] = c["_block"]
    funnel = {}
    for d in c["_dels"]:
        for o in data.outcomes(d):
            if o["stage"] == "funnel" and o["reported_on"] <= CUTOFF.get(c["_scope"]["case_id"], "9999") and o["count"] is not None:
                funnel[o["event"]] = funnel.get(o["event"], 0) + o["count"]
    if funnel:
        row["funnel_counts"] = funnel
    event = REQ.get(c["_scope"]["case_id"], {}).get("success_event")
    hist = [{"count": o["count"], "published": o["reported_on"], "note": o["measurement_definition"] or "initial report"}
            for d in c["_dels"] for o in data.outcomes(d)
            if o["event"] == event and o["count"] is not None and o["reported_on"] <= CUTOFF.get(c["_scope"]["case_id"], "9999")]
    if len(hist) > 1:
        row["report_history"] = hist
    if p["name"] == "net_value" and p["value"] is not None and c["spend_usd"]:
        row["net_value_per_dollar"] = round(p["value"] / c["spend_usd"], 2)
    return row


CUTOFF, REQ = {}, {}  # case_id -> as_of / request, for tool rows


class Case:
    """Tool implementations over one request's deterministic draft plan."""

    def __init__(self, req):
        self.req = req
        CUTOFF[req["case_id"]], REQ[req["case_id"]] = req["as_of"], req
        self.draft = plan.build(req)
        self.cells = self.draft["_cells"]
        self.seen = ""  # every tool result text, for validating what the model writes
        self.inspected = set()

    def query_performance(self):
        rules = {k: (sorted(v) if isinstance(v, set) else v) for k, v in self.req["_rules"].items()}
        out = {"request": {k: self.req[k] for k in ("case_id", "question", "as_of", "budget_usd", "objective",
                                                    "success_event", "secondary_metric", "secondary_operator",
                                                    "secondary_limit_pct")},
               "parsed_constraints": rules,
               "cells": [_cell_row(c) for c in self.cells],
               "fixed_booking_plan": self.req["_rules"].get("booking_plan"),
               "completed_test_ids": [c["comparison_id"] for c in self.draft["comparisons_json"] if c["status"] == "analyzed"],
               "engine_allocation": self.draft["allocations_json"],
               "engine_proposed_test": next((c for c in self.draft["comparisons_json"] if c["status"] == "proposed"),
                                            None),
               "unallocated_budget_usd": self.draft["unallocated_budget_usd"],
               "engine_rationale": self.draft["rationale"]}
        return json.dumps(out, default=str, ensure_ascii=False)

    def get_brief(self):
        b = data.brief(self.req["campaign_id"])
        return b["text"][:2500] or "No brief file found."

    def get_completed_tests(self):
        tests = [c for c in self.draft["comparisons_json"] if c["status"] == "analyzed"]
        return json.dumps(tests, default=str) if tests else "No completed comparison covers this request's deliveries."

    def inspect_creative(self, ad_variant_id):
        import creative
        ad = data.ad(ad_variant_id)
        if not ad:
            return f"Unknown ad {ad_variant_id}."
        self.inspected.add(ad_variant_id)
        e = creative.entry(ad) or {}
        cells = [c for c in self.cells if c["ad_variant_id"] == ad_variant_id]
        segs = [creative.seg_text(s) for c in cells for d in c["_dels"] for s in data.segments(d)
                if s["reported_on"] <= self.req["as_of"]]
        draft = creative.fallback(self.req, cells or self.cells, [{"_cell": cells[0], "ad_variant_id": ad_variant_id}]
                                  if cells else [])
        out = {"ad": ad_variant_id, "brand": ad["brand"], "source": ad["ad_source"], "copy": ad["ad_copy"],
               "cta": ad["cta"], "media": (ad["media_path"] or "none (caption only)").splitlines()[0],
               "media_notes": e or "no inspection notes", "current_opening": creative.current_state(cells, ad_variant_id, "opening"),
               "seconds_played": [round(x, 1) for x in creative.played(cells, ad_variant_id)] if segs else None, "segments": segs[:6],
               "placement_requirements": [_cell_row(c).get("creative_requirement") for c in cells if c.get("_gate")],
               "drafted_test_idea": draft[0] if draft else None}
        return json.dumps(out, default=str, ensure_ascii=False)

    def run_tool(self, name, args):
        fn = {"query_performance": self.query_performance, "get_brief": self.get_brief,
              "get_completed_tests": self.get_completed_tests, "inspect_creative": self.inspect_creative}.get(name)
        if fn is None:
            return f"Unknown tool {name}.", True
        try:
            text = fn(**args)
        except Exception as e:  # a tool bug must not crash the run
            return f"Tool error: {e}", True
        self.seen += "\n" + text
        return text, False


HEDGE = re.compile(r"needs a decision|cannot change the engine|is not reserved|supported spend is \$0|"
                   r"should not be (?:funded|booked|reserved)|I would not fund|decision is open", re.I)
NUM = re.compile(r"\$?\d[\d,]*(?:\.\d+)?%?")


def _num(s):
    try:
        return float(s.replace(",", "").lstrip("$").rstrip("%"))
    except ValueError:
        return None


def check_rationale(text, seen, req, allocations, is_rationale=True):
    """Numbers must come from tool results (directly or by one arithmetic step), and every funded ad and
    amount must be named, so the text cannot drift from the engine's decision."""
    pool = sorted({v for v in (_num(n) for n in NUM.findall(seen + " " + json.dumps(req, default=str))) if v is not None})
    small = [v for v in pool if abs(v) < 1e6][:400]
    derived = set(pool)
    for i, x in enumerate(small):
        derived.add(round(100 - x, 2))
        for y in small[i:]:
            derived.update((round(x + y, 2), round(abs(x - y), 2), round(x * y, 2)))
            if y:
                derived.update((round(x / y, 2), round(100 * x / y, 2)))
            if x:
                derived.update((round(y / x, 2), round(100 * y / x, 2)))
    bad = []
    text_ = re.sub(r"[“\"][^”\"]*[”\"]", " ", text or "")  # quoted creative text is checked as a quote, not as figures
    plain = re.sub(r"\b[a-z-]+[_-]\d+\b|\d{4}-\d\d-\d\d|\d\d:\d\d", " ", text_)
    for n in NUM.findall(plain):
        v = _num(n)
        if v is None or v in derived or (v == int(v) and 0 <= v <= 10):
            continue
        if any(abs(v - d) <= 0.011 for d in derived if abs(d - v) < 1):
            continue
        bad.append(n)
    for a in allocations:
        amt = f"${a['allocation_usd']}"
        if a["ad_variant_id"] not in (text or "") or amt not in (text or "").replace(",", ""):
            bad.append(f"missing {a['ad_variant_id']} {amt}")
    funded = {x["ad_variant_id"] for x in allocations}
    wrong = funding_claims(text) - funded if is_rationale else set()
    if wrong:
        bad.append(f"says to fund {sorted(wrong)}, but the plan funds {sorted(funded) or 'nothing'}")
    if allocations and re.search(r"\bnothing can go live|\bno (?:paid )?(?:ad|unit) (?:can|is funded|into|should)", text or "", re.I):
        bad.append("says nothing is funded, but the plan funds " + ", ".join(sorted(funded)))
    if allocations and HEDGE.search(text or ""):
        bad.append("contradicts or leaves open the engine's decision")
    if not text or len(text.split()) > 140:
        bad.append("length")
    return bad


def _norm(s):
    return " ".join(re.findall(r"[a-z0-9$%.]+", (s or "").lower()))


def check_creative(cr, seen, ads):
    if not isinstance(cr, dict):
        return ["not an object"]
    bad = []
    if cr.get("ad_variant_id") not in ads:
        bad.append("unknown ad")
    ref = (cr.get("reference") or "").strip()
    pool = _norm(json.loads(json.dumps(seen)))
    stamps = re.findall(r"\d\d:\d\d", ref)
    if stamps and not all(s in seen for s in stamps):
        bad.append("timestamp not in tool results")
    quotes = [q for q in re.findall(r"[“\"]([^”\"]{4,})[”\"]", ref)]
    if quotes:
        if not all(_norm(q) in pool for q in quotes):
            bad.append("quoted text not in tool results")
    elif ref and not stamps:
        words = [w for w in _norm(ref).split() if len(w) > 2]
        if words and sum(w in pool for w in words) / len(words) < 0.7:
            bad.append("reference not grounded in tool results")
    return bad


JARGON = re.compile(r"\bengine(?:'s|’s)?\b|\bscope_\d+|\b[a-z]+(?:_[a-z]+)+\b", re.I)


def problems(submitted, case, req):
    """Everything the validator would reject, phrased so the model can correct it once."""
    out = []
    r = submitted.get("rationale")
    bad = check_rationale(r, case.seen, req, case.draft["allocations_json"])
    if bad:
        out.append("rationale: not supported by tool results or incomplete: " + ", ".join(bad[:6]))
    tc = submitted.get("test_conclusion")
    if tc:
        bad = check_rationale(tc, case.seen, req, [], is_rationale=False)
        if bad:
            out.append("test_conclusion: not supported by tool results: " + ", ".join(bad[:6]))
    if any(c["status"] == "analyzed" for c in case.draft["comparisons_json"]) and not tc:
        out.append("test_conclusion: a completed test exists, so state what it supports and what it does not")
    cr = submitted.get("creative")
    eligible = {c["scope"]["scope_id"] for c in case.cells if str(c["_scope"]["eligible"]) == "1"}
    runnable = {c["ad_variant_id"] for c in case.cells if c["scope"]["scope_id"] in eligible}
    wants = plan.wants_test(req) or bool(submitted.get("propose_test"))
    t = submitted.get("test")
    if wants and not isinstance(t, dict) and not req["_rules"].get("followup_if_zero"):
        out.append("test: the request calls for a test or creative follow-up, so propose_test must be true with a full test")
    if isinstance(t, dict):
        if t.get("scope_id") not in eligible:
            out.append(f"test.scope_id: must be one of the eligible scopes {sorted(eligible)}")
        held, varied = " | ".join(t.get("held_fixed") or []).lower(), (t.get("varied") or "").lower()
        for word in ("cta", "copy", "caption", "image", "video", "opening"):
            if re.search(rf"\b{word}\b", varied) and re.search(rf"(?:^|\| )(?:the |same |current )*{word}\b(?! (?:outside|apart|after|below|other))", held):
                out.append(f"test.held_fixed: '{word}' is also what varies; say exactly which part stays the same")
        if len(t.get("held_fixed") or []) < 3:
            out.append("test.held_fixed: name at least the audience, placement and offer")
    if rules.result_deadline(req["question"], int(req["as_of"][:4])) is None:
        for name, text in (("rationale", r), ("test_conclusion", tc)):
            if re.search(r"\b(?:review|result|readout) (?:date|deadline|window)\b|\b\d+-hour\b|\bwithin (?:\w+|\d+) days\b", text or "", re.I) \
                    and not re.search(r"\bno\b[^.]{0,30}(?:review|result|readout) (?:date|deadline)|not state|isn't stated|is not stated|none is stated|does not give",
                                      text or "", re.I) and not re.search(r"within \w+ days", req["question"], re.I):
                out.append(f"{name}: the request states no result or review date, so do not claim timing works or fails")
    if wants and re.search(r"no (?:follow-?up |further |new )?(?:a/b )?test is needed", r or "", re.I):
        out.append("rationale: says no test is needed, but the plan proposes one")
    if isinstance(cr, dict) and cr.get("ad_variant_id") and cr["ad_variant_id"] not in runnable:
        out.append(f"creative.ad_variant_id: {cr['ad_variant_id']} has no eligible placement here; use one of {sorted(runnable)}")
    banned = {ad for ad in runnable if all(c.get("_gate") and not c["_gate"]["complies"] for c in case.cells
                                           if c["ad_variant_id"] == ad and c["scope"]["scope_id"] in eligible)}
    if isinstance(cr, dict) and cr.get("ad_variant_id") in banned and runnable - banned:
        out.append(f"creative.ad_variant_id: {cr['ad_variant_id']} may not run in this placement; build on {sorted(runnable - banned)}")
    if isinstance(cr, dict) and re.search(r"opening|first (?:shot|frame|second)", cr.get("element") or "", re.I):
        import creative
        stamp = re.search(r"(\d\d):(\d\d)", cr.get("reference") or "")
        start = creative.played(case.cells, cr.get("ad_variant_id"))[0]
        if stamp and cr.get("ad_variant_id") and int(stamp.group(1)) * 60 + int(stamp.group(2)) <= start + 1:
            out.append("creative.reference: viewers already see that moment first, so opening on it changes nothing")
    if isinstance(cr, dict):
        bad = check_creative(cr, case.seen, runnable | {None})
        if bad:
            out.append("creative: " + "; ".join(bad))
        ad = data.ad(cr.get("ad_variant_id") or "")
        new_cta = re.findall(r"[“\"]([^”\"]{3,30})[”\"]", cr.get("proposed_change") or "")
        if ad and "cta" in (cr.get("element") or "").lower() and new_cta and new_cta[-1].strip().lower() == (ad["cta"] or "").lower():
            out.append(f"creative.proposed_change: “{ad['cta']}” is already this ad's CTA, so nothing would change")
        if ad and "cta" in (cr.get("element") or "").lower() and (ad["cta"] or "").lower() not in (cr.get("reference") or "").lower():
            out.append(f"creative.reference: this ad's CTA is “{ad['cta']}”; quote that")
    if not re.search(r"order|unit", req["success_event"]) and not re.search(r"\borders?\b", req["question"]):
        for name, text in (("rationale", r), ("test_conclusion", tc)):
            if re.search(r"\b(?:fulfilled|per|paid) orders?\b", text or "", re.I):
                out.append(f"{name}: this client does not count orders; name the result the request counts")
    out += [f"rationale: {g}" for g in coverage_gaps(req["question"], r)]
    texts = [("rationale", r), ("test_conclusion", tc)]
    if isinstance(t, dict):
        texts += [(f"test.{k}", t.get(k)) for k in ("arm_a", "arm_b", "varied", "decision_rule")]
    if isinstance(cr, dict):
        texts += [(f"creative.{k}", cr.get(k)) for k in ("element", "proposed_change", "reason")]
    for name, text in texts:
        words = sorted({w for w in JARGON.findall(re.sub(r"\b(?:ad|delivery)_\d+|\bab-test_\d+", "", text or ""))})
        if words:
            out.append(f"{name}: internal wording, use plain client language instead of: " + ", ".join(words[:6]))
    return out


def _loop_anthropic(req, case, trace, client):
    messages = [{"role": "user", "content": f"Request {req['case_id']} (cutoff {req['as_of']}):\n{req['question']}"}]
    submitted = last = None
    retries = 0
    for _ in range(MAX_TURNS):
        try:
            r = client.messages.create(model=MODEL, max_tokens=4000, system=SYSTEM, tools=TOOLS,
                                       output_config={"effort": "low"}, messages=messages)
        except anthropic.APIError as e:
            llm.log("agent_error", case=req["case_id"], error=str(e)[:300])
            trace["fallbacks"].append(f"api error: {type(e).__name__}")
            break
        u = r.usage
        llm.log("agent_call", case=req["case_id"], model=MODEL, input_tokens=u.input_tokens,
                output_tokens=u.output_tokens, stop_reason=r.stop_reason)
        if r.stop_reason in ("refusal", "max_tokens"):
            trace["fallbacks"].append(f"stop_reason {r.stop_reason}")
            break
        messages.append({"role": "assistant", "content": r.content})
        calls = [b for b in r.content if b.type == "tool_use"]
        if not calls:
            messages.append({"role": "user", "content": "Call submit_plan with your decisions."})
            continue
        results = []
        for b in calls:
            if b.name == "submit_plan":
                issues = problems(b.input, case, req)
                trace["steps"].append({"tool": "submit_plan", **({"rejected": issues} if issues else {})})
                last = b.input
                if issues and retries < 2:
                    retries += 1
                    results.append({"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                                    "content": "Rejected. Fix and resubmit:\n- " + "\n- ".join(issues)})
                    continue
                submitted = b.input
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": "Plan received."})
                continue
            text, err = case.run_tool(b.name, b.input)
            trace["steps"].append({"tool": b.name, "input": b.input, "error": err})
            results.append({"type": "tool_result", "tool_use_id": b.id, "content": text, "is_error": err})
        if submitted is not None:
            break
        messages.append({"role": "user", "content": results})
    return submitted or last


OAI_TOOLS = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                 "strict": True, "parameters": t["input_schema"]}} for t in TOOLS]


def _loop_openai(req, case, trace):
    import openai
    oai = llm.openai_client()
    model = llm.OPENAI_MODELS["agent"]
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": f"Request {req['case_id']} (cutoff {req['as_of']}):\n{req['question']}"}]
    submitted = last = None
    retries = 0
    for _ in range(MAX_TURNS):
        try:
            llm.check_budget()
            r = oai.chat.completions.create(model=model, messages=messages, tools=OAI_TOOLS,
                                            max_completion_tokens=8000)
        except (openai.APIError, llm.BudgetExceeded) as e:
            llm.log("agent_error", case=req["case_id"], error=str(e)[:300])
            trace["fallbacks"].append(f"api error: {type(e).__name__}")
            break
        u = r.usage
        choice = r.choices[0]
        llm.log("agent_call", case=req["case_id"], model=model, input_tokens=u.prompt_tokens,
                output_tokens=u.completion_tokens, stop_reason=choice.finish_reason)
        if choice.finish_reason == "length":
            trace["fallbacks"].append("stop_reason max_tokens")
            break
        msg = choice.message
        calls = msg.tool_calls or []
        messages.append({"role": "assistant", "content": msg.content,
                         "tool_calls": [{"id": c.id, "type": "function",
                                         "function": {"name": c.function.name, "arguments": c.function.arguments}}
                                        for c in calls]} if calls else {"role": "assistant", "content": msg.content or ""})
        if not calls:
            messages.append({"role": "user", "content": "Call submit_plan with your decisions."})
            continue
        for c in calls:
            try:
                args = json.loads(c.function.arguments or "{}")
            except ValueError:
                args = None
            if c.function.name == "submit_plan" and isinstance(args, dict):
                issues = problems(args, case, req)
                trace["steps"].append({"tool": "submit_plan", **({"rejected": issues} if issues else {})})
                last = args
                if issues and retries < 2:
                    retries += 1
                    messages.append({"role": "tool", "tool_call_id": c.id, "content": "Rejected. Fix and resubmit:\n- "
                                     + "\n- ".join(issues)})
                    continue
                submitted = args
                messages.append({"role": "tool", "tool_call_id": c.id, "content": "Plan received."})
                continue
            if args is None:
                text, err = "Invalid JSON arguments.", True
            else:
                text, err = case.run_tool(c.function.name, args)
            trace["steps"].append({"tool": c.function.name, "input": args, "error": err})
            messages.append({"role": "tool", "tool_call_id": c.id, "content": text})
        if submitted is not None:
            break
    return submitted or last


def run(req, client=None):
    """Run the agent loop for one request. Returns (decisions, trace)."""
    client = client or llm.client
    case = Case(req)
    trace = {"case_id": req["case_id"], "steps": [], "fallbacks": []}
    if llm.PROVIDER == "openai":
        submitted = _loop_openai(req, case, trace)
    else:
        submitted = _loop_anthropic(req, case, trace, client)
    if submitted is None:
        trace["fallbacks"].append("no plan submitted")
        return None, trace
    return accept(submitted, case, req, trace)


UNITS = {  # what each client counts, in the words of its own requests
    "first_confirmed_two_channel_cross_post": "confirmed two-channel cross-post",
    "attended_qualified_token_spend_demo": "attended qualified demo",
    "verified_first_sandbox_campaign_published": "verified first sandbox campaign",
    "unique_confirmed_ai_factory_guide_download": "confirmed guide download",
    "unique_confirmed_intended_guide_download": "confirmed guide download",
    "verified_eligible_in_store_purchase": "receipt-verified in-store purchase",
    "four_distinct_lines_active_and_ports_complete": "completed four-line household",
    "verified_first_published_working_project": "verified first published project",
    "attended_eligible_kangoo_e_tech_test_drive": "attended test drive",
    "confirmed_eligible_kit_request": "confirmed eligible kit request",
    "first_verified_assigned_workflow_after_install": "first verified workflow",
    "first_submitted_review_of_passing_agent_change": "first submitted review",
    "eligible_attributed_first_app_open": "eligible first app open",
    "first_completed_eligible_trade_in_estimate": "completed eligible trade-in estimate",
    "confirmed_eligible_gift_claim": "confirmed gift claim",
    "first_completed_assigned_test_mode_checkout": "completed test-mode checkout",
}


def right_unit(text, req):
    """Name the result this client counts where the text says "fulfilled order" for something that is not an order."""
    unit = UNITS.get(req["success_event"])
    if not text or not unit or re.search(r"\borders?\b", req["question"]):
        return text
    plural = re.sub(r"y$", "ie", unit) + "s"
    plural = plural.replace("purchasess", "purchases")
    text = re.sub(r"\b(?:first )?fulfilled orders\b", plural, text)
    return re.sub(r"\b(?:first )?fulfilled order\b", unit, text)


def accept(submitted, case, req, trace):
    """Keep the parts of a submitted plan that pass validation; the rest falls back to the deterministic version."""
    if isinstance(submitted.get("creative"), str):  # a model occasionally sends the object as a JSON string
        try:
            submitted["creative"] = json.loads(submitted["creative"])
        except ValueError:
            submitted["creative"] = None
    for k in ("rationale", "test_conclusion"):
        fixed = right_unit(submitted.get(k), req)
        if fixed != submitted.get(k):
            trace.setdefault("corrected", []).append(f"{k}: result named as the request counts it")
            submitted[k] = fixed
    issues = problems(submitted, case, req)
    timing = any(x.startswith("rationale: the request states no result") for x in issues)
    cr_bad = any(x.startswith("creative") for x in issues)
    if submitted.get("rationale") and (timing or cr_bad):
        # Drop only the sentences that depend on the rejected claim; the rest of the answer stands on its own.
        drop = []
        if timing:
            drop.append(r"review|deadline|\btiming\b|\d+-hour|within \w+ days")
        if cr_bad:
            drop.append(r"\btest(?:s|ing|ed)? (?:only|whether|the|a|an|one|ad_\d+|that)\b|\b(?:run|propose|isolat\w+)\b|\brepeat (?:by|it on|that|the)")
        keep = [x for x in re.split(r"(?<=[.!?])\s+(?=[A-Z“])", submitted["rationale"]) if not re.search("|".join(drop), x, re.I)]
        text = " ".join(keep) + (" The request states no result date, so timing cannot be judged." if timing else "")
        trial = problems({**submitted, "rationale": text}, case, req)
        if not any(x.startswith("rationale") for x in trial):
            submitted["rationale"] = text
            trace.setdefault("corrected", []).append("rationale: dropped sentences that relied on a rejected claim")
            issues = trial

    def ok(part):
        bad = [x for x in issues if x.startswith((part + ":", part + "."))]
        if bad:
            trace["fallbacks"].append(f"{part} rejected: " + "; ".join(x.split(": ", 1)[-1] for x in bad)[:220])
        return not bad

    dec = {"propose_test": bool(submitted.get("propose_test")), "creative": None, "test": None, "test_conclusion": None,
           "rationale": None}
    if submitted.get("creative") and ok("creative"):
        dec["creative"] = submitted["creative"]
    if isinstance(submitted.get("test"), dict) and ok("test"):
        dec["test"] = submitted["test"]
    if submitted.get("test_conclusion") and any(c["status"] == "analyzed" for c in case.draft["comparisons_json"]) \
            and ok("test_conclusion"):
        dec["test_conclusion"] = " ".join(submitted["test_conclusion"].split())
    if ok("rationale"):
        text = submitted["rationale"].strip()
        if submitted.get("creative") and not dec["creative"] and re.search(r"\btest(?:ing)?\b|\bversion\b", text, re.I):
            trace["fallbacks"].append("rationale rejected: it describes a creative change that was not accepted")
        else:
            dec["rationale"] = text
    trace["decisions"] = submitted
    return dec, trace


def replay(req, saved, run_id):
    """Re-validate decisions saved from an earlier agent run against the current engine and rules. No model call."""
    case = Case(req)
    case.run_tool("query_performance", {})
    case.run_tool("get_brief", {})
    case.run_tool("get_completed_tests", {})
    ads = {c["ad_variant_id"] for c in case.cells} | {x["ad_id"] for x in data.table("ads")
                                                      if x["campaign_id"] == req["campaign_id"]}
    for ad in sorted(ads):
        case.run_tool("inspect_creative", {"ad_variant_id": ad})
    trace = {"case_id": req["case_id"], "replayed_from_run": run_id, "steps": [], "fallbacks": []}
    return accept(json.loads(json.dumps(saved)), case, req, trace)
