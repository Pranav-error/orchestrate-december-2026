"""Offline checks (no model): python3 code/test_engine.py"""
import csv
import json

import creative
import data
import plan
import rules

creative.USE_LLM = False
gold = {r["case_id"]: r for r in csv.DictReader(open(data.DATA / "sample_output.csv", encoding="utf-8"))}
key = lambda xs: sorted((a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in xs)
for q in data.requests(data.DATA / "sample_marketing_requests.csv"):
    p = plan.build(q)
    assert key(p["allocations_json"]) == key(json.loads(gold[q["case_id"]]["allocations_json"])), q["case_id"]

full = {q["case_id"]: q for q in data.requests(data.DATA / "marketing_requests.csv")}
p = plan.build(full["case_59"])  # block: floor(135/1024.2*160)=21 orders x (9.20-0.55) - 135 = 46.65
assert p["allocations_json"][0]["ad_variant_id"] == "ad_101"
assert p["allocations_json"][0]["allocation_usd"] == 135
p = plan.build(full["case_82"])  # shared cap $110 across ad_135 + ad_136
assert sum(a["allocation_usd"] for a in p["allocations_json"]) == 110
slots = rules.test_slots(next(l for l in data.table("ad_limits") if l["limit_id"] == "ad-limit_698")["reason"], 2026)
assert [s["result_date"] for s in slots] == ["2026-02-26", "2026-02-25"]
p = plan.build(full["case_55"])  # settled zero is reported as 0, not null
assert any(m["qualifying_outcomes"] == 0 for m in p["decision_metrics_json"])
p = plan.build(full["case_394"])  # video opening cites a catalog timestamp and a segment report
cr = p["creative_recommendations_json"][0]
assert cr["element"] == "video opening" and cr["reference"].startswith("00:04") and cr["source_id"].startswith("video-segment")
alloc = lambda c: {a["ad_variant_id"]: a["allocation_usd"] for a in plan.build(full[c])["allocations_json"]}
assert alloc("case_93") == {"ad_214": 155} and alloc("case_454") == {"ad_215": 155}  # signed handoff beats the draft
assert alloc("case_323") == {"ad_05": 120}  # signed count (13) beats the later operational dashboard (27)
assert alloc("case_293") == {"ad_13": 60, "ad_12": 60}  # fixed options booked whole: 20 orders, 4/40 = 10%
assert alloc("case_442") == {"ad_13": 42, "ad_12": 58}  # the 12% per-market cap rules out the Seattle standalone
assert alloc("case_642") == {"ad_191": 140}  # open audit, worst case 2/100 passes the 2% limit
assert alloc("case_643") == {"ad_107": 140}  # worst case 3/100 fails, the settled English ad is funded
assert alloc("case_516") == {"ad_11": 125} and alloc("case_132") == {"ad_09": 125}  # the request names the creative
assert alloc("case_639") == {} and alloc("case_638") == {"ad_188": 150}  # wrong address without / with the signed crop
t = [c for c in plan.build(full["case_52"])["comparisons_json"] if c["status"] == "analyzed"][0]
assert t["arms"] == ["arm_01", "arm_02"] and t["arm_results"][1]["delivery_ids"] == ["delivery_622"]  # refill not pooled
t = [c for c in plan.build(full["case_457"])["comparisons_json"] if c["status"] == "analyzed"][0]
assert t["arm_results"][1]["delivery_ids"] == ["delivery_618", "delivery_619"]  # clean roster: pooled

# The agent's rationale validator (agent.check_rationale): seen = the tool output the model saw.
import agent  # noqa: E402
import creative_llm  # noqa: E402
seen, al = "engine allocation ad_13 110; cost per outcome 6.0, uninstall rate 3.33%, limit 10%", [{"ad_variant_id": "ad_13", "allocation_usd": 110}]
ok = "Fund ad_13 with $110: $6.00 per order and 3.33% uninstalls, within the 10% limit."
assert agent.check_rationale(ok, seen, {}, al) == []
assert any("57.5" in b for b in agent.check_rationale(ok + " Its rate fell 57.5% overnight.", seen, {}, al))  # invented figure
assert agent.check_rationale("Fund ad_13: $6.00 per order.", seen, {}, al)  # funded amount not stated
assert agent.check_rationale(ok + " I would not fund it.", seen, {}, al)  # contradicts the decision
assert agent.check_rationale(ok + " Also fund ad_12 with $110.", seen, {}, al)  # names an ad the plan does not fund

# Constraint wording the rules do not parse is reported, not silently ignored.
assert rules.unparsed("The shared cap now applies to ad_1 and ad_2 combined.") == ["shared cap"]
assert not any(rules.unparsed(q["question"]) for q in full.values())

# Three visual verdicts: the majority wins and a tie fails closed.
R, A = creative_llm.Review, creative_llm.AdCheck
v = lambda *xs: [R(checks=[A(ad_variant_id="ad_1", complies=x, evidence=str(x))]) for x in xs]
assert creative_llm.majority(v(True, True, False)).checks[0].complies is True
assert creative_llm.majority(v(True, False, False)).checks[0].votes == "2/3"
assert creative_llm.majority(v(True, False)).checks[0].complies is False

# Visual checks fail closed: with a model expected but no verdict returned, a gated ad is not funded.
creative.USE_LLM, real = True, creative_llm.review
creative_llm.review = lambda req, cells: {}
try:
    assert alloc("case_93") == {}, "an unverified creative was funded"
finally:
    creative.USE_LLM, creative_llm.review = False, real
print("ok")
