"""Independent re-solve of the funding decision (factored verification).

A model receives the request and the raw dataset records, never the engine's answer, and works out the allocation on
its own. Disagreements are leads to investigate, not verdicts: neither side is assumed right.

    python3 code/evaluation/independent_check.py [--sample] [case_id ...]
    python3 code/evaluation/independent_check.py --rescore     compare saved answers with the current output.csv (free)
"""
import csv
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import data  # noqa: E402
import llm  # noqa: E402

MODEL = "gpt-5.5"
PROMPT = """You are auditing a media budget decision. Work only from the request and the raw records.

Standing rules:
- Evidence counts only if published on or before as_of. A report that is blank, or settles after as_of, is pending. Ignore
  dashboard placeholders. Use the latest visible report per delivery and metric; pool deliveries of one ad in one scope.
- Fund only eligible scopes, with a settled primary result that meets the secondary limit (operator as written).
- Caps: the scope's max_spend_usd, and the ad limit in force at as_of for that ad and scope (signed or current limits
  beat provisional, preliminary or superseded ones; limits effective after as_of do not apply).
- Rank by the request's objective and fill the best option up to its caps, then the next, until the budget is used. Several
  placements, and several ads in one placement, can be funded. Leave the rest unallocated.
- Any rule, option, cap, value or condition stated in the request itself overrides these defaults. Read the request closely.
- Placement notes about what a creative must show or say: use "creative_check" as the settled answer for that ad.

Return JSON: {"special_rules": [request-specific constraints you applied, short], "allocations": [{"ad_id": str,
"scope_id": str, "usd": number}], "reason": "one or two sentences with the key numbers"}"""


def payload(q, gates):
    out = {"request": {k: v for k, v in q.items() if not k.startswith("_")}, "scopes": []}
    for s in data.scopes(q["case_id"]):
        row = {k: v for k, v in s.items() if k != "case_id" and v not in (None, "")}
        row["ad_limits"] = [{k: v for k, v in l.items() if k != "scope_id" and v is not None} for l in data.limits(s["scope_id"])]
        row["deliveries"] = []
        for d in data.deliveries(s["scope_id"]):
            ad = data.ad(d["ad_id"])
            if ad and ad["ad_source"] != "campaign":
                continue
            row["deliveries"].append({
                "delivery_id": d["delivery_id"], "ad_id": d["ad_id"], "date": d["delivery_date"], "spend_usd": d["spend_usd"],
                "creative_check": gates.get((q["case_id"], s["scope_id"], d["ad_id"])),
                "outcomes": [{k: v for k, v in o.items() if k not in ("report_id", "delivery_id")} for o in data.outcomes(d["delivery_id"])],
                "secondary": [{k: v for k, v in o.items() if k not in ("report_id", "delivery_id")} for o in data.secondaries(d["delivery_id"])]})
        out["scopes"].append(row)
    return json.dumps(out, default=str, ensure_ascii=False)


def solve(q, gates):
    try:
        r = llm.openai_client().chat.completions.create(
            model=MODEL, response_format={"type": "json_object"}, max_completion_tokens=12000,
            messages=[{"role": "system", "content": PROMPT}, {"role": "user", "content": payload(q, gates)}])
        llm.log("independent_check", case=q["case_id"], model=MODEL, input_tokens=r.usage.prompt_tokens,
                output_tokens=r.usage.completion_tokens)
        return json.loads(r.choices[0].message.content)
    except Exception as e:  # a failed audit of one case is reported, not hidden
        return {"error": f"{type(e).__name__}: {str(e)[:200]}"}


def main():
    sample = "--sample" in sys.argv
    only = [a for a in sys.argv[1:] if a.startswith("case_")]
    reqs = data.requests(data.DATA / ("sample_marketing_requests.csv" if sample else "marketing_requests.csv"))
    ref = data.DATA / "sample_output.csv" if sample else data.ROOT / "output.csv"
    mine = {r["case_id"]: {(a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"]))
                           for a in json.loads(r["allocations_json"])} for r in csv.DictReader(open(ref, encoding="utf-8"))}
    gates = {}
    tr = HERE / ("sample_traces.jsonl" if sample else "agent_traces.jsonl")
    for line in open(tr, encoding="utf-8"):
        t = json.loads(line)
        for c in t["cells"]:
            if c.get("creative_gate"):
                gates[(t["case_id"], c["scope"]["scope_id"], c["ad_variant_id"])] = \
                    "complies" if c["creative_gate"]["complies"] else "does not comply"
    out = HERE / ("independent_check_sample.jsonl" if sample else "independent_check.jsonl")
    if "--rescore" in sys.argv:
        rows = [json.loads(l) for l in open(out, encoding="utf-8")]
        for r in rows:
            r["reference"] = sorted(mine[r["case_id"]])
            r["agree"] = {tuple(x) for x in r["independent"]} == mine[r["case_id"]]
        out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        return print(f"agree {sum(r['agree'] for r in rows)}/{len(rows)} with the current output")
    reqs = [q for q in reqs if not only or q["case_id"] in only]
    data.ad("ad_01"), data.outcomes("x"), data.secondaries("x"), data.limits("x"), data.deliveries("x"), data.scopes("x")
    with ThreadPoolExecutor(16) as pool:
        res = list(pool.map(lambda q: solve(q, gates), reqs))
    agree, rows = 0, []
    for q, r in zip(reqs, res):
        theirs = {(a["ad_id"], a["scope_id"], round(float(a["usd"]), 2)) for a in r.get("allocations", []) if float(a["usd"]) > 0}
        same = "error" not in r and theirs == mine[q["case_id"]]
        agree += same
        rows.append({"case_id": q["case_id"], "agree": same, "reference": sorted(mine[q["case_id"]]),
                     "independent": sorted(theirs), **{k: r.get(k) for k in ("special_rules", "reason", "error")}})
    if not only:
        out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    print(f"agree {agree}/{len(rows)}", "errors", sum(bool(r["error"]) for r in rows))
    for r in rows:
        if not r["agree"]:
            print(r["case_id"], "REF", r["reference"], "| IND", r["independent"], "|", r["special_rules"], "|", r["reason"] or r["error"])


if __name__ == "__main__":
    main()
