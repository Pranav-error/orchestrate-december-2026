"""Wording checks shared on purpose by the agent's validator and the evaluator: which ads a text says to fund,
and which parts of a request the rationale must answer. They are not independent evidence; the evaluator's metric,
limit, cap and date checks are computed separately."""
import re

import data

FUND = re.compile(r"\b(?:fund|book|reserve|run|buy|commit|authoriz\w+|assign|approve|put|go live[^.;:]{0,20}? with|spend[^.;:]{0,25}? on|"
                  r"allocat\w+[^.;:]{0,25}? to|give)\b(?:(?!\b(?:not|never|no|only after|instead of|rather than|over|versus|than)\b)[^.;:]){0,45}?\b(ad_\d+)", re.I)

NOT = re.compile(r"\b(?:not|never|cannot|can't|don't|no|neither|would|if|could|should we|whether)\b[^.;:]{0,25}$", re.I)

_ADS = {x["ad_id"]: x for x in data.table("ads")}

def funding_claims(text):
    """Ads the text says to fund, from sentences such as "Fund ad_12 with $55" that are not negated or conditional."""
    text = text or ""
    return {m.group(1).lower() for m in FUND.finditer(text)
            if not NOT.search(text[max(0, m.start() - 30):m.start()])
            and not re.search(r"\btest\b|follow-up|nothing", text[m.start():m.end() + 25], re.I)
            and (_ADS.get(m.group(1).lower()) or {}).get("ad_source", "campaign") == "campaign"}

COVERAGE = [  # parts of a request that the rationale itself must answer
    (r"What can we claim", r"\bclaim", "say what can be claimed"),
    (r"where could we repeat it", r"\brepeat|\breuse|\bextend|\broll (?:it )?out|\bnot (?:yet )?(?:eligible|approved)", "say where it could be repeated"),
    (r"Explain which breakdown matters", r"\b(?:device|iOS|Android|web|desktop|mobile|OS|operating system|region|market|channel|placement|platform|language|audience|age)\b",
     "name the breakdown (device, OS, region, channel, language or audience) that separates the funded delivery"),
    (r"apply the proposed creative edit", r"\b(?:yes|no|not yet|cannot|can't|can)\b", "answer yes or no on applying the edit"),
]

def coverage_gaps(question, rationale):
    return [msg for ask, ans, msg in COVERAGE if re.search(ask, question, re.I) and not re.search(ans, rationale or "", re.I)]
