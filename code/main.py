"""Entry point: python3 code/main.py [--sample] [--no-llm] [--replay [--report]]

With a model key: writes output.csv at the repository root (or code/runs/sample_output.csv with --sample),
then the agent traces, the per-case evaluation and the usage report.
--no-llm: rules only, written under code/runs/; nothing else is touched.
--replay: rebuilds the submitted plans from the run's saved decisions and compares them with output.csv.
  --report also rewrites evaluation.md and usage_report.md from the shipped traces and call log.
"""
import csv
import json
import sys
from pathlib import Path

import data
import plan

HERE = Path(__file__).resolve().parent
COLS = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
        "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]


def natural(cid):
    return int(cid.split("_")[1])


def write(rows, path):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLS)
        for r in sorted(rows, key=lambda r: natural(r["case_id"])):
            w.writerow([json.dumps(r[c], ensure_ascii=False, separators=(",", ":")) if c.endswith("_json")
                        else r[c] for c in COLS])


def check(path, req_path):
    errs = []
    raw = open(path, encoding="utf-8", newline="").read()
    if "\r\n" in raw:
        errs.append("CRLF line endings")
    if raw.split("\n", 1)[0] != ",".join(COLS):
        errs.append("header mismatch")
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    want = {r["case_id"] for r in data.requests(req_path)}
    got = [r["case_id"] for r in rows]
    if len(got) != len(set(got)):
        errs.append("duplicate case_id")
    if set(got) != want:
        errs.append(f"case_id mismatch: missing {sorted(want - set(got))[:5]} extra {sorted(set(got) - want)[:5]}")
    for r in rows:
        for c in COLS:
            if c.endswith("_json"):
                v = json.loads(r[c])
                if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
                    errs.append(f"{r['case_id']} {c} is not an array of objects")
        float(r["unallocated_budget_usd"])
    return errs


def trace(q, p):
    """What the agent retrieved and decided for one case (the scored agent trace)."""
    return {"case_id": q["case_id"], "as_of": q["as_of"],
            "rules": {k: (sorted(v) if isinstance(v, set) else v) for k, v in q.get("_rules", {}).items()},
            "scopes": data.scopes(q["case_id"]),
            "cells": [{**plan.public(c), "deliveries": c["_dels"], "reports": c["_refs"],
                       "limit": c["_limit"] and c["_limit"]["limit_id"], "block": c.get("_block"),
                       "creative_gate": c.get("_gate")} for c in p["_cells"]],
            "allocations": p["allocations_json"], "unallocated": p["unallocated_budget_usd"]}


DECISIONS = HERE / "evaluation" / "agent_decisions.jsonl"


def run_case(q, use_agent, saved=None):
    """Agent decisions (validated) on top of the deterministic engine; rules alone if the agent fails."""
    import agent
    if saved is not None:
        s = saved.get(q["case_id"])
        if not s:
            return plan.build(q), {"case_id": q["case_id"], "fallbacks": ["no saved decision"]}
        dec, tr = agent.replay(q, s["decisions"], s["run"])
        return plan.build(q, dec), tr
    if not use_agent:
        return plan.build(q), {"case_id": q["case_id"], "agent": "off", "fallbacks": ["rules only"]}
    try:
        dec, tr = agent.run(q)
    except Exception as e:  # never lose a case to an agent bug
        dec, tr = None, {"case_id": q["case_id"], "fallbacks": [f"agent crashed: {type(e).__name__}: {e}"]}
    return plan.build(q, dec), tr


def rewrite_reports(reqs, plans, llm):
    """--replay --report: rewrite evaluation.md and usage_report.md from the shipped traces and call log, with no model call."""
    sys.path.insert(0, str(HERE / "evaluation"))
    import evaluate_plans
    ev_md, usage = HERE / "evaluation" / "evaluation.md", HERE / "evaluation" / "usage_report.md"
    old = ev_md.read_text(encoding="utf-8") if ev_md.exists() else ""
    a, b = old.find("## Against the worked sample plans"), old.find("## Agent behaviour")
    keep = old[a:b] if 0 <= a < b else ""  # sample accuracy comes from the live run, which also ran the samples
    traces = {t["case_id"]: t["agent"] for t in map(json.loads, open(HERE / "evaluation" / "agent_traces.jsonl", encoding="utf-8"))}
    evaluate_plans.run(reqs, plans, traces=[traces.get(q["case_id"]) for q in reqs])
    ev_md.write_text(ev_md.read_text(encoding="utf-8").replace("## Agent behaviour", keep + "## Agent behaviour", 1), encoding="utf-8")
    if not Path(llm.LOG_PATH).exists():
        llm.LOG_PATH = str(HERE / "evaluation" / "final_run_calls.jsonl")
    tail = usage.read_text(encoding="utf-8") if usage.exists() else ""
    tail = tail[tail.find("\nProvider:"):] if "\nProvider:" in tail else ""
    run = next(iter({r["run"] for r in map(json.loads, open(DECISIONS, encoding="utf-8"))}))
    sids = {q["case_id"] for q in data.requests(data.DATA / "sample_marketing_requests.csv")}
    usage.write_text(llm.usage_report(llm.PRICE, len(reqs), run=run, sample_ids=sids) + tail, encoding="utf-8")
    print("rewrote", ev_md.name, "and", usage.name)


def main():
    from concurrent.futures import ThreadPoolExecutor
    sample = "--sample" in sys.argv
    replay = "--replay" in sys.argv and not sample
    use_llm = "--no-llm" not in sys.argv and not replay
    saved = {r["case_id"]: r for r in map(json.loads, open(DECISIONS, encoding="utf-8"))} if replay else None
    req_path = data.DATA / ("sample_marketing_requests.csv" if sample else "marketing_requests.csv")
    out_path = HERE / "runs" / "sample_output.csv" if sample else data.ROOT / "output.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    import creative
    import llm
    if use_llm and not llm.available():
        sys.exit("No model credentials. Add a key to .env (see .env.example), or use --replay (rebuild the submitted plans) or "
                 "--no-llm (rules only, written to code/runs/).")
    if not use_llm and not replay:  # never touches output.csv or the submitted run's reports
        out_path = HERE / "runs" / ("sample_rules_output.csv" if sample else "rules_output.csv")
    import shutil
    if use_llm and not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        sys.exit("ffmpeg and ffprobe are required for the video checks (macOS: brew install ffmpeg; Debian/Ubuntu: "
                 "apt-get install ffmpeg). Use --no-llm to run without a model.")
    creative.USE_LLM = use_llm
    if replay:
        creative.SAVED = {c: r.get("visual_checks") or {} for c, r in saved.items()}
        out_path = HERE / "runs" / "replay_output.csv"
        out_path.parent.mkdir(parents=True, exist_ok=True)
    reqs = data.requests(req_path)
    import rules
    odd = {q["case_id"]: rules.unparsed(q["question"]) for q in reqs if rules.unparsed(q["question"])}
    if odd:  # the rules would plan these as if the constraint were absent
        print(f"WARNING: {len(odd)} requests state a constraint in wording the rules do not parse: {odd}")
    plan.build(reqs[0])  # warm the shared indexes before threads start
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda q: run_case(q, use_llm, None if sample else saved), reqs))
    plans = [p for p, _ in results]
    api_fail = sum(1 for _, t in results if any(f.startswith(("api error", "agent crashed")) for f in t.get("fallbacks", [])))
    unverified = sum(1 for p in plans if any((c.get("_gate") or {}).get("by") == "unverified" for c in p["_cells"]))
    api_fail += unverified
    if use_llm and api_fail > 0.05 * len(reqs):
        bad = HERE / "runs" / "failed_run_output.csv"
        write(plans, bad)
        sys.exit(f"ABORTED: {api_fail}/{len(reqs)} cases hit API errors or unverified creative checks (credits, auth or outage). Nothing was "
                 f"overwritten; this run's rows are in {bad}. Fix the API access and rerun.")
    if replay:  # a check on output.csv: no report, trace or submission file is written
        write(plans, out_path)
        if not (data.ROOT / "output.csv").exists():
            sys.exit(f"wrote {out_path}. There is no output.csv beside code/ to compare it with.")
        same = out_path.read_bytes() == (data.ROOT / "output.csv").read_bytes()
        print(f"replay of run {next(iter(saved.values()))['run']}: {'identical to' if same else 'DIFFERS from'} output.csv ({out_path})")
        if same and "--report" in sys.argv:
            rewrite_reports(reqs, plans, llm)
        sys.exit(0 if same else 1)
    if not sample and out_path.exists():  # keep the previous submission file
        import time
        (HERE / "runs" / "backups").mkdir(parents=True, exist_ok=True)
        shutil.copy2(out_path, HERE / "runs" / "backups" / f"output-{time.strftime('%m%d-%H%M%S')}.csv")
    write(plans, out_path)
    if use_llm and not sample:  # keep this run's validated-input decisions so --replay can reproduce output.csv offline
        import llm as _llm
        DECISIONS.write_text("".join(json.dumps({"case_id": q["case_id"], "run": _llm.RUN_ID,
                                                 "model": _llm.OPENAI_MODELS["agent"] if _llm.PROVIDER == "openai" else "claude-haiku-5-5",
                                                 "decisions": t.get("decisions"),
                                                 "visual_checks": {c["ad_variant_id"]: c["_gate"] for c in p["_cells"]
                                                                   if (c.get("_gate") or {}).get("by") == "model"}},
                                                ensure_ascii=False) + "\n"
                                     for q, (p, t) in zip(reqs, results)), encoding="utf-8")
    errs = check(out_path, req_path)
    if not use_llm:  # rules-only runs write nothing outside code/runs/
        sys.path.insert(0, str(HERE / "evaluation"))
        import evaluate_plans
        bad = sum(evaluate_plans.check_case(q, p)[0] == "FAIL" for q, p in zip(reqs, plans))
        print(f"contract: {errs[:10] or 'OK'}; evaluator: {len(plans) - bad} PASS, {bad} FAIL; wrote {out_path} (rules only: "
              "visual requirements use the hand-written verdicts in manual_review.json; output.csv was not changed)")
        sys.exit(1 if errs else 0)
    print("contract:", "OK" if not errs else errs[:10])
    fb = sum(1 for _, t in results if t.get("fallbacks"))
    print(f"agent: {len(results) - fb} cases fully agent-decided, {fb} with at least one fallback")
    name = "sample_traces.jsonl" if sample else "agent_traces.jsonl"
    with open(HERE / "evaluation" / name, "w", encoding="utf-8") as f:
        for q, (p, t) in zip(reqs, results):
            f.write(json.dumps({**trace(q, p), "agent": t}, ensure_ascii=False, default=str) + "\n")
    sys.path.insert(0, str(HERE / "evaluation"))
    import evaluate_plans
    sample_plans = None
    if not sample:  # the main report also carries the worked-sample accuracy (same mode as this run)
        sreqs = data.requests(data.DATA / "sample_marketing_requests.csv")
        with ThreadPoolExecutor(max_workers=8) as pool:
            sample_plans = [p for p, _ in pool.map(lambda q: run_case(q, use_llm), sreqs)]
    evaluate_plans.run(reqs, plans, sample=sample, traces=[t for _, t in results], sample_plans=sample_plans)
    if not sample:
        text = llm.usage_report(llm.PRICE, len(reqs), run=llm.RUN_ID, sample_ids={q["case_id"] for q in sreqs})
        if use_llm:
            agent_m, vis_m = ((llm.OPENAI_MODELS["agent"], llm.OPENAI_MODELS["vision"]) if llm.PROVIDER == "openai"
                              else ("claude-haiku-5-5", "claude-opus-5-5"))
            votes = "three calls per case that needs one, majority verdict" if llm.PROVIDER == "openai" else "one call per case that needs one"
            text += (f"\nProvider: {llm.PROVIDER}. The agent loop runs on {agent_m}; visual creative checks run on {vis_m} "
                     f"({votes}). Amounts, metrics, test costs and dates come from deterministic code; rationales, test "
                     "designs, test conclusions and creative text are written by the agent. Prices are the provider's list "
                     "prices per million tokens, without cached-input discounts.\n")
        (HERE / "evaluation" / "usage_report.md").write_text(text, encoding="utf-8")
    print("wrote", out_path)


if __name__ == "__main__":
    main()
