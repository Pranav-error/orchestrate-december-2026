"""Creative recommendations and creative-requirement checks.

Text rules settle what needs no media; creative_llm.py looks at the images and video frames. An ad whose creative cannot be
verified against a placement requirement is never funded.
"""
import json
import re
from pathlib import Path

import data
import engine
import plan

USE_LLM = False


def fmt_ms(ms):
    s = int(ms) // 1000
    return f"{s // 60:02d}:{s % 60:02d}"


def first_sentence(text):
    parts = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    return parts[1] if len(parts) > 1 else parts[0]


CATALOG = json.load(open(Path(__file__).with_name("creative_catalog.json"), encoding="utf-8"))
PEER_Q = re.compile(r"idea from the peer creative|Can we use ([\w’'&. -]+?) to set an engagement target", re.I)
DRAFT_Q = re.compile(r"draft creative question is [‘'“\"](.+?)[’'”\"]", re.I)


def media_key(ad):
    p = (ad or {}).get("media_path") or ""
    p = p.split("\n")[0].strip()
    return p[len("media/"):] if p.startswith("media/") else p


def entry(ad):
    return CATALOG.get(media_key(ad))


def ts(a, b):
    return f"{fmt_ms(a * 1000)}–{fmt_ms(b * 1000)}"


def segment_at(cells, ad_id, sec, as_of):
    """Segment report of this ad's deliveries that covers second `sec`, with its CTA clicks."""
    for c in cells:
        if c["ad_variant_id"] != ad_id:
            continue
        for dl in c["_dels"]:
            for sg in data.segments(dl):
                if sg["reported_on"] <= as_of and sg["segment_start_ms"] <= sec * 1000 < sg["segment_end_ms"]:
                    return sg
    return None


def seg_text(sg):
    rate = 100 * (sg["cta_clicks"] or 0) / sg["playbacks_at_start"] if sg["playbacks_at_start"] else 0
    return (f"{sg['segment_report_id']} ({fmt_ms(sg['segment_start_ms'])}–{fmt_ms(sg['segment_end_ms'])}): "
            f"{sg['playbacks_at_start']} playbacks at start, {sg['playbacks_at_end']} at end, {sg['cta_clicks']} CTA clicks "
            f"({rate:.1f} per 100)")


def played(cells, ad_id):
    """(start, stop) in seconds of the footage viewers were served, from the segment reports."""
    ss = [s for c in cells if c["ad_variant_id"] == ad_id for d in c["_dels"] for s in data.segments(d)]
    return (min(s["segment_start_ms"] for s in ss) / 1000, max(s["segment_end_ms"] for s in ss) / 1000) if ss else (0, 10 ** 6)


def current_state(cells, ad_id, element):
    """What this element of the ad is today, for the test's description."""
    ad = data.ad(ad_id) or {}
    e = entry(ad) or {}
    if "cta" in element.lower():
        return f"CTA “{ad.get('cta')}”"
    if re.search(r"copy|line|sentence|caption|wording", element, re.I):
        return f"copy “{plan.clip(ad.get('ad_copy'), 160)}”"
    if e.get("scenes"):
        t = played(cells, ad_id)[0]
        return "opens on " + next((x for x in e["scenes"] if x[0] <= t < x[1]), e["scenes"][0])[2]
    return e.get("detail") or ad.get("ad_copy") or ""


def event(req):
    return req["success_event"].replace("_", " ")


def pick_base(req, cells, allocs):
    if allocs:
        return allocs[0]["_cell"]
    elig = [c for c in cells if str(c["_scope"]["eligible"]) == "1"]
    return (elig or cells or [None])[0]


COPY_Q = re.compile(r"\b(?:write|draft|add|test)\b[^.?]{0,40}\b(?:sentence|line|wording)\s+that\s+([^.?]{8,140}?)(?=,? and (?:specify|state|give|explain)|[.?])", re.I)
INTENT = re.compile(r"\b(?:a|an|the|one|single|controlled)\s+(?:[\w/-]+\s+){0,3}(?:test|experiment|edit|cut)\s+"
                    r"(?:that|of|which|to)\s+([^.?]{8,160})[.?]", re.I)


def fallback(req, cells, allocs, force=False):
    """One creative recommendation, aimed at what the request asks the test to do."""
    out = _compose(req, cells, allocs, force)
    m = INTENT.search(req["question"])
    if out and m:
        out[0]["proposed_change"] += f" The request asks for a test that {m.group(1).strip()}; this edit is built to do that."
    return out


def _compose(req, cells, allocs, force=False):
    """One creative recommendation built from the creative catalog and the case's own records."""
    q = req["question"]
    if not force and not plan.wants_test(req) and not PEER_Q.search(q):
        return []
    base = pick_base(req, cells, allocs)
    if base is None:
        return []
    ad_id = base["ad_variant_id"]
    ad = data.ad(ad_id)
    e = entry(ad) or {}
    gate = base.get("_gate")
    seen = re.sub(r"^manual review: ", "", gate["evidence"]) if gate else ""
    keep = f" Keep what the placement requirement needs ({plan.clip(seen, 160)})." if gate and gate.get("complies") else ""
    m = PEER_Q.search(q)
    if m:
        peers = [a for a in data.table("ads") if a["campaign_id"] == req["campaign_id"] and a["ad_source"] != "campaign"]
        named = (m.group(1) or "").lower() if m.lastindex else ""
        ref = (req.get("_rules") or {}).get("reference_delivery")
        ref_ad = next((x["ad_id"] for x in data.table("delivery_report") if x["delivery_id"] == ref), None) if ref else None
        peer = next((p for p in peers if p["ad_id"] == ref_ad), None) or next(
            (p for p in peers if named and named.split()[0] in (p["brand"] or "").lower()), peers[0] if peers else None)
        pe = entry(peer) if peer else None
        if peer and pe:
            return [{"ad_variant_id": ad_id, "element": "opening frame (peer-inspired)",
                     "reference": f"{peer['ad_id']} ({peer['brand']}): {pe['detail']}",
                     "proposed_change": f"Test {ad_id} with {pe['change']}, using {ad['brand']}'s own product and offer; "
                                        f"keep the copy, CTA, audience and placement.{keep}",
                     "reason": (f"The peer creative is an idea source only: its engagement comes from a different goal, "
                                f"audience and measurement window, so it is not a benchmark for {event(req)}. "
                                f"Fund the edit only if qualifying outcomes improve and {req['secondary_metric']} stays "
                                f"{req['secondary_operator']} {req['secondary_limit_pct']}%."),
                     "source_id": peer["ad_id"]}]
    d = DRAFT_Q.search(q)
    w = COPY_Q.search(q)
    if w:  # the request asks for a copy change: a sentence / line / wording, not the visuals
        line = first_sentence(ad["ad_copy"])
        goal = w.group(1).strip()
        return [{"ad_variant_id": ad_id, "element": "primary copy", "reference": line,
                 "proposed_change": f"Lead the copy with one new sentence that {goal}, placed before “{line}”; keep the "
                                    f"rest of the copy, the media and the {ad['cta']} CTA unchanged.{keep}",
                 "reason": f"The request asks for a testable sentence; changing only the copy lets a difference in "
                           f"{event(req)} be credited to that sentence.",
                 "source_id": ad_id}]
    scenes = e.get("scenes")
    if scenes:
        start, stop = played(cells, ad_id)
        a, b, what = e["product"]
        now = next((x for x in scenes if x[0] <= start < x[1]), scenes[0])
        body = [x for x in scenes[:-1] if x[0] > start + 0.5 and x[0] < stop and x[2] != now[2]
                and not re.search(r"end card|logo|title card", x[2], re.I)]
        if a <= start + 0.5 or what == now[2] or a >= stop or re.search(r"end card|logo", what, re.I):
            if not body:  # nothing later in the served cut is worth moving forward: test the copy instead
                scenes = None
            else:
                a, b, what = max(body, key=lambda x: x[0] == e["product"][0])
    if scenes:
        sg = segment_at(cells, ad_id, a, req["as_of"])
        first = segment_at(cells, ad_id, 0, req["as_of"])
        if d:
            change = (f"Build the variant the draft question describes (“{d.group(1)}”) and change nothing else: the "
                      f"current cut opens on {now[2]} ({ts(now[0], now[1])}) and reaches {what} at "
                      f"{ts(a, b)}.{keep}")
        else:
            change = f"Open with {what} ({ts(a, b)}) instead of the current opening ({now[2]}).{keep}"
        reason = f"The product moment arrives at {ts(a, b)}; moving proof earlier tests whether it lifts {event(req)}."
        if sg and first and first is not sg:
            reason += f" Segment report: opening {seg_text(first)}; product moment {seg_text(sg)}."
        elif first:
            reason += f" Segment report: {seg_text(first)}."
        reason += " Fund the cut only if qualifying outcomes confirm it."
        return [{"ad_variant_id": ad_id, "element": "video opening", "reference": f"{ts(a, b)}: {what}",
                 "proposed_change": change, "reason": reason,
                 "source_id": (sg or first or {}).get("segment_report_id") or ad_id}]
    if e.get("detail"):
        change = (f"Answer the draft question “{d.group(1)}”: {e['change'][0].lower() + e['change'][1:]}"
                  if d else e["change"])
        return [{"ad_variant_id": ad_id, "element": e["element"], "reference": e["detail"],
                 "proposed_change": change + "." + keep,
                 "reason": f"Only the {e['element']} changes, so a difference in {event(req)} can be credited to it.",
                 "source_id": ad_id}]
    line = first_sentence(ad["ad_copy"])
    return [{"ad_variant_id": ad_id, "element": "copy line", "reference": line,
             "proposed_change": (f"Answer the draft question “{d.group(1)}” in the copy" if d else
                                 f"Rewrite “{line}” to name the qualifying step") + f", keeping the {ad['cta']} CTA.{keep}",
             "reason": "Caption-only unit: only the copy line changes, so a win can be credited to it.",
             "source_id": ad_id}]


MANUAL = json.load(open(Path(__file__).with_name("manual_review.json"), encoding="utf-8"))["reviews"]


SAVED = {}  # case_id -> {ad: verdict}; set only by main.py --replay


def manual(c):
    import creative_llm
    text = creative_llm.need(c) or ""
    return next((r for r in MANUAL if r["ad"] == c["ad_variant_id"] and r["requirement"] in text), None)


def review(req, cells):
    """Creative requirement checks: text rules first, then the model for what needs the media itself."""
    import creative_llm
    for c in cells:
        if creative_llm.need(c):
            g = text_gate(creative_llm.need(c), data.ad(c["ad_variant_id"]), c["_dels"])
            if g is not None:
                c["_gate"] = {"complies": g[0], "evidence": g[1], "by": "rule",
                              "final": not VISUAL.search(creative_llm.need(c))}
    checks = creative_llm.review(req, cells) if USE_LLM else {}
    for c in cells:
        g = c.get("_gate") or {}
        if not creative_llm.need(c) or g.get("final") or not g.get("complies", True):
            continue
        m = None if USE_LLM else manual(c)
        chk = checks.get(c["ad_variant_id"])
        old = SAVED.get(req["case_id"], {}).get(c["ad_variant_id"])
        if old:
            c["_gate"] = dict(old)
            continue
        if chk is not None:
            c["_gate"] = {"complies": chk.complies, "evidence": chk.evidence, "votes": chk.votes, "by": "model"}
        elif m is not None:  # no model available: labelled as manual in the output
            c["_gate"] = {"complies": m["complies"], "evidence": "manual review: " + m["evidence"], "by": "manual review"}
        elif engine.fundable(req, c):  # fail closed: an unverified creative is never funded
            c["_gate"] = {"complies": False, "evidence": "the creative could not be checked against the placement requirement",
                          "by": "unverified"}


def with_source(req, cells, rec):
    """Attach the record behind a recommendation: the segment report covering its timestamp, else the ad."""
    m = re.search(r"(\d\d):(\d\d)", rec.get("reference") or "")
    if m and rec.get("ad_variant_id"):
        sg = segment_at(cells, rec["ad_variant_id"], int(m.group(1)) * 60 + int(m.group(2)), req["as_of"])
        if sg:
            rec["source_id"] = sg["segment_report_id"]
            return rec
    rec["source_id"] = rec["ad_variant_id"]
    return rec


VISUAL = re.compile(r"\b(visible|visibly|show\w*|image|footage|frame|shot|view|photo|render|artwork|cover|hero|"
                    r"on screen|picture|still|sequence|opening|scene|wrapper|legible|readable)\b", re.I)


def text_gate(reason, ad, dels):
    """Requirement checks that need no image: caption-only, max played length, copy language, CTA label.

    Returns (complies, evidence) or None when the requirement needs the media itself.
    """
    t = reason or ""
    checks = []
    if re.search(r"caption-only|send no attached image or video", t):
        checks.append((not ad["media_path"], f"media attached: {ad['media_path'] or 'none (caption only)'}"))
    m = re.search(r"maximum (\d+)-second video slot", t)
    if m and (ad["media_path"] or "").endswith(".mp4"):
        segs = [s for d in dels for s in data.segments(d)]
        if segs:
            a, b = min(s["segment_start_ms"] for s in segs), max(s["segment_end_ms"] for s in segs)
            checks.append((b - a <= int(m.group(1)) * 1000,
                           f"played window {fmt_ms(a)}–{fmt_ms(b)} ({b - a} ms) vs {m.group(1)}-second slot"))
    m = re.search(r"only the (\w+) body copy|offer explanation in (\w+) body copy|requires the [^.]*? in (\w+) body copy", t)
    if m:
        lang = next(g for g in m.groups() if g)
        is_ascii = all(ord(ch) < 0x0900 for ch in ad["ad_copy"])
        want_english = lang.lower() == "english"
        checks.append((is_ascii == want_english, f"body copy starts “{ad['ad_copy'][:50]}”"))
    m = re.search(r"uses (Book Now|Learn More|Install Now|Shop Now|Download)", t)
    if m:
        checks.append((ad["cta"].lower() == m.group(1).lower(), f"CTA “{ad['cta']}” vs required “{m.group(1)}”"))
    if not checks:
        return None
    return all(ok for ok, _ in checks), "; ".join(ev for _, ev in checks)
