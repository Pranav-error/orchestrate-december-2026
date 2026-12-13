"""Visual checks: does an ad's creative meet a placement requirement?

Images are sent as they are, galleries card by card, videos as frames from the window that played (1 fps, 4 fps in the
opening second). Verdicts are kept in memory for the current run only.
"""
import hashlib
import json
import re
import subprocess
import tempfile
import threading
from pathlib import Path

from pydantic import BaseModel

import data
import llm
import engine

GENERIC = re.compile(r"^(Placement approval|Current signed spend|Current approved ceiling|Approved local backup|"
                     r"Signed placement clearance for the current rollout\.?$|Earlier provisional|Next allocation|"
                     r"Provisional|Revised placement|Updated operations|Next release|Signed indivisible|"
                     r"Signed account finance|Next-cycle|The dealer|Boston operations|The creative names)")
GATE_MODEL = "claude-opus-5-5"  # Anthropic path only; on OpenAI llm.OPENAI_MODELS["vision"] is used
SYSTEM = ("You review ad creatives for a marketing agency. Judge only from the requirement text, the ad copy, "
          "and the frames or image you are shown. Cite exact timestamps (MM:SS), visible image details, or exact copy "
          "lines. If you cannot see what the requirement needs, say it does not comply. Keep each evidence under 40 words.")


class AdCheck(BaseModel):
    ad_variant_id: str
    complies: bool
    evidence: str  # timestamp, image detail or copy line
    votes: str = ""  # set by majority(), kept in the trace


class Review(BaseModel):
    checks: list[AdCheck]


CREATIVE = re.compile(r"\b(must|requires?|required|visible|show\w*|slot|caption|artwork|image|footage|copy|CTA|"
                      r"cleared only|presentation|render|cut|frame|opening|Book Now|Learn More|Install Now)\b", re.I)


def requirement(limit):
    """True when an ad limit says what the creative itself must show or say."""
    t = (limit or {}).get("reason") or ""
    return bool(t) and not GENERIC.match(t) and "result date" not in t and bool(CREATIVE.search(t))


def need(c):
    """The creative condition this ad must meet here: the signed limit's, or one stated in the request."""
    return c["_limit"]["reason"] if requirement(c["_limit"]) else c.get("_request_requirement")


def frames(path, played_ms=None, step=1.0, cap=12, start_ms=0):
    """Extract up to `cap` frames at 1 fps (within the played window if known)."""
    out = Path(tempfile.mkdtemp(prefix="frames_"))
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                str(path)], capture_output=True, text=True).stdout.strip() or 0)
    end = min(dur, played_ms / 1000) if played_ms else dur
    start = min(start_ms / 1000, end)
    step = max(step, (end - start) / cap)
    ts = [round(start + i * step, 2) for i in range(int((end - start) / step) + 1)][:cap]
    if start < 1 <= end:  # the opening second at 4 fps: requirements often say "in the first second"
        ts = sorted(set(ts) | {round(start + q, 2) for q in (0.25, 0.5, 0.75) if start + q < 1})
    files = []
    for t in ts:
        f = out / f"t{t:06.2f}.jpg"
        subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1",
                        "-vf", "scale=360:-1", str(f), "-y"], capture_output=True)
        if f.exists():
            files.append((t, str(f)))
    return files, dur


def media_for(ad_id, dels):
    a = data.ad(ad_id)
    paths = [x.strip() for x in ((a or {}).get("media_path") or "").splitlines() if x.strip()]
    if len(paths) > 1:  # swipe gallery: every card, in order
        files = [str(data.DATA / x) for x in paths if (data.DATA / x).exists()][:8]
        return files, f"swipe gallery of {len(paths)} images (cards in order)", []
    p = data.DATA / paths[0] if paths else None
    if p is None or not p.exists():
        return [], "no media", []
    if p.suffix.lower() == ".mp4":
        segs = [s for d in dels for s in data.segments(d)]
        played = max((s["segment_end_ms"] for s in segs), default=None)
        first = min((s["segment_start_ms"] for s in segs), default=0)
        fs, dur = frames(p, played, start_ms=first)
        seg_txt = "; ".join(f"{s['segment_report_id']} {s['segment_start_ms']}-{s['segment_end_ms']}ms "
                            f"playbacks {s['playbacks_at_start']}->{s['playbacks_at_end']} cta {s['cta_clicks']}"
                            for s in segs)
        return [f for _, f in fs], (f"video {dur:.1f}s; frames at "
                                    + ", ".join(f"{t:g}s" for t, _ in fs)
                                    + (f"; played window {first}-{played} ms" if played else "")
                                    + (f"; segments: {seg_txt}" if seg_txt else "")), [s["segment_report_id"] for s in segs]
    return [str(p)], f"image {p.name}", []




def _key(prompt, files):
    """Prompt plus media identity. Temp frame paths are random, so frames are keyed by their bytes."""
    h = hashlib.sha256(prompt.encode())
    for f in files:
        h.update(hashlib.sha256(Path(f).read_bytes()).digest())
    return h.hexdigest()[:20]


_MEMO = {}  # this run only: the draft and the final plan of a case ask the same question once
_LOCK = threading.Lock()


def majority(reviews):
    """Per ad, the verdict most reviews gave, with evidence from a review that gave it."""
    import collections
    tally = collections.defaultdict(list)
    for rv in reviews:
        for c in rv.checks:
            tally[c.ad_variant_id].append(c)
    checks = []
    for ad, cs in tally.items():
        yes = [c for c in cs if c.complies]
        no = [c for c in cs if not c.complies]
        win = yes if len(yes) > len(no) else no
        checks.append(AdCheck(ad_variant_id=ad, complies=win[0].complies,
                              evidence=win[0].evidence, votes=f"{len(win)}/{len(cs)}"))
    return Review(checks=checks)


def _cached(prompt, files):
    key = _key(prompt, files)
    with _LOCK:
        if key in _MEMO:
            return _MEMO[key]
    r = llm.ask(prompt, Review, system=SYSTEM, files=files, model=GATE_MODEL)
    if r is not None and llm.PROVIDER == "openai":  # single OpenAI verdicts were noisy: majority of three
        votes = [r] + [x for x in (llm.ask(prompt, Review, system=SYSTEM, files=files) for _ in range(2)) if x]
        r = majority(votes)
    with _LOCK:
        _MEMO[key] = r
    return r


def review(req, cells):
    """{ad: verdict} for the ads that would be funded but must meet a creative requirement first."""
    reqs = {}
    for c in cells:
        if need(c) and engine.fundable(req, c) and (c["_limit"] is None or (c["_limit"]["max_spend_usd"] or 0) > 0) \
                and not (c.get("_gate") or {}).get("final"):
            reqs.setdefault(need(c), set()).add(c["ad_variant_id"])
    if not reqs:
        return {}
    ads = sorted({a for v in reqs.values() for a in v})
    files, blocks = [], []
    for ad_id in ads:
        a = data.ad(ad_id)
        dels = [d for c in cells if c["ad_variant_id"] == ad_id for d in c["_dels"]]
        fs, desc, _ = media_for(ad_id, dels)
        files += fs
        blocks.append(f"- {ad_id}: copy “{a['ad_copy']}”; CTA “{a['cta']}”; media {desc} "
                      f"({len(fs)} attachments in order)")
    prompt = (f"Client request ({req['case_id']}): {req['question']}\n"
              f"Objective: {req['objective']}; limit: {req['secondary_metric']} {req['secondary_operator']} "
              f"{req['secondary_limit_pct']}%.\n\nCandidate ads (attachments follow this order):\n" + "\n".join(blocks))
    prompt += "\n\nPlacement requirements to check:\n" + "\n".join(
        f"- For {', '.join(sorted(v))}: {k}" for k, v in reqs.items())
    prompt += ("\nFor every candidate ad named under a requirement, say whether its actual creative complies with "
               "the creative demands in it (what must be visible, CTA, copy, length of the portion that played). "
               "The requirement text IS the signed approval: never look for a signature, handoff, clearance, quote "
               "or performance data inside the creative. If the requirement names an approved crop or render of "
               "the same asset, judge the ad as it would run in that render. Something required to be visible in "
               "the played window must appear for a meaningful part of it, not in every frame. If a requirement names the dimension an artwork is about, its own printed message "
               "presenting that dimension meets it; the chart does not also have to plot it. Text printed inside "
               "the image or video (titles, labels, overlays) is part of the artwork; 'caption' means the post copy "
               "outside the media. A 'supplied' caption or CTA means that ad's own "
               "catalogue copy, so each candidate satisfies it with the copy listed for it. Post copy that every candidate shares cannot decide between them: judge what "
               "each ad's own creative shows.")
    r = _cached(prompt, files)
    if r is None:
        llm.log("visual_check_failed", case=req["case_id"])
        return {}
    return {x.ad_variant_id: x for x in r.checks}
