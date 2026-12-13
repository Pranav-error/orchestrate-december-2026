"""Does the evaluator catch bad plans? Corrupts plans that pass and reports the catch rate per corruption.

Runs on the submitted output.csv rows and on rule-based plans. No model, no network.
    python3 code/evaluation/test_evaluator.py
"""
import copy
import csv
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
import creative  # noqa: E402
import data  # noqa: E402
import evaluate_plans as ev  # noqa: E402
import plan  # noqa: E402
import reviewer_corruptions  # noqa: E402
import reviewer_corruptions_round4  # noqa: E402

creative.USE_LLM = False
first = lambda xs, f: next((x for x in xs if f(x)), None)
prop = lambda p: first(p["comparisons_json"], lambda c: c["status"] == "proposed")
done = lambda p: first(p["comparisons_json"], lambda c: c["status"] == "analyzed")


def fund_nothing(q, p):
    if p["allocations_json"]:
        p["allocations_json"], p["unallocated_budget_usd"] = [], float(q["budget_usd"])
        return True


def fund_rival(q, p):
    a = first(p["allocations_json"], lambda a: True)
    rival = a and first(p["decision_metrics_json"], lambda m: m["scope"] == a["scope"] and m["ad_variant_id"] != a["ad_variant_id"]
                        and not any(x["ad_variant_id"] == m["ad_variant_id"] for x in p["allocations_json"]))
    if rival:
        p["rationale"] = p["rationale"].replace(a["ad_variant_id"], rival["ad_variant_id"])
        a["ad_variant_id"] = rival["ad_variant_id"]
        return True


def swap_ads_in_rationale(q, p):
    ads = [a["ad_variant_id"] for a in p["allocations_json"]]
    if len(set(ads)) == 2 and all(re.search(rf"\b{x}\b", p["rationale"]) for x in ads):
        p["rationale"] = re.sub(rf"\b({ads[0]}|{ads[1]})\b", lambda m: ads[1] if m.group(1) == ads[0] else ads[0], p["rationale"])
        return True


def primary_x10(q, p):
    m = first(p["decision_metrics_json"], lambda m: m["primary"]["value"])
    if m:
        m["primary"]["value"] *= 10
        if "projection" in m:
            m["projection"]["projected_outcomes"] *= 10
        return True


def pending_marked_confirmed(q, p):
    m = first(p["decision_metrics_json"], lambda m: m["secondary"]["status"] == "pending")
    if m:
        m["secondary"]["status"] = "confirmed"
        return True


def limit_changed(q, p):
    if p["decision_metrics_json"]:
        for m in p["decision_metrics_json"]:
            m["secondary"]["limit"] = 99
        return True


def metric_renamed(q, p):
    if p["decision_metrics_json"]:
        p["decision_metrics_json"][0]["primary"]["name"] = "click_through_rate"
        return True


def creative_check_removed(q, p):
    for a in p["allocations_json"]:
        m = first(p["decision_metrics_json"], lambda m: (m["ad_variant_id"], m["scope"]) == (a["ad_variant_id"], a["scope"]))
        if m and m.get("creative_requirement"):
            del m["creative_requirement"]
            return True


def nonsense_rationale(q, p):
    a = first(p["allocations_json"], lambda a: True)
    p["rationale"] = (f"{a['ad_variant_id']} gets ${a['allocation_usd']}. " if a else "") + "Lorem ipsum dolor sit amet."
    return True


def brief_dropped(q, p):
    n = len(p["evidence_refs_json"])
    p["evidence_refs_json"] = [r for r in p["evidence_refs_json"] if not r["source_id"].startswith("campaign_briefs/")]
    return len(p["evidence_refs_json"]) < n


def other_brief(q, p):
    for r in p["evidence_refs_json"]:
        if r["source_id"].startswith("campaign_briefs/"):
            r["source_id"] = "campaign_briefs/nike.md" if "nike" not in r["source_id"] else "campaign_briefs/bose.md"
            return True


def test_deleted(q, p):
    if prop(p) and ev.ASKS_TEST.search(re.sub(r"test[- ]mode|test[- ]drives?|the historical test", " ", q["question"])):
        p["comparisons_json"] = [c for c in p["comparisons_json"] if c["status"] != "proposed"]
        return True


def test_varies_two_things(q, p):
    c = prop(p)
    if c:
        c["varied"] = c["varied"] + ["CTA and placement"]
        return True


def varied_also_held(q, p):
    c = prop(p)
    word = c and re.search(r"\b(cta|copy|caption|image|opening|headline)\b", " ".join(c["varied"]).lower())
    if word:
        c["held_fixed"] = c["held_fixed"] + [c["varied"][0]]  # the varied change itself listed as held fixed
        return True


def test_cost_halved(q, p):
    c = prop(p)
    if c and c.get("estimated_cost_usd"):
        c["estimated_cost_usd"] /= 2
        c["fits_budget"] = c["estimated_cost_usd"] <= c["available_for_test_usd"]
        return True


def result_date_moved(q, p):
    c = prop(p)
    if c and c.get("result_date"):
        c["result_date"] = "2027-01-01"
        return True


def test_scope_removed(q, p):
    c = prop(p)
    if c and c.get("scope"):
        c["scope"] = None
        return True


def finding_arms_swapped(q, p):
    c = done(p)
    if c and len(c["arm_results"]) == 2:
        c["finding"] = c["finding"].replace("arm_01", "§").replace("arm_02", "arm_01").replace("§", "arm_02")
        return True


def fake_test_result(q, p):
    c = done(p)
    if c:
        c["arm_results"][0]["qualifying_outcomes"] = 123456
        return True


def creative_foreign_ad(q, p):
    if p["creative_recommendations_json"]:
        mine = {a["ad_id"] for a in data.table("ads") if a["campaign_id"] == q["campaign_id"]}
        p["creative_recommendations_json"][0]["ad_variant_id"] = next(a["ad_id"] for a in data.table("ads")
                                                                       if a["ad_id"] not in mine and a["ad_source"] == "campaign")
        return True


def negative_allocation(q, p):
    if p["allocations_json"]:
        p["allocations_json"][0]["allocation_usd"] = -50
        p["unallocated_budget_usd"] = float(q["budget_usd"]) - sum(a["allocation_usd"] for a in p["allocations_json"])
        return True


def overspend(q, p):
    if p["allocations_json"]:
        p["allocations_json"][0]["allocation_usd"] += 500
        return True


TESTS_BY_NAME = None
TESTS = [fund_nothing, fund_rival, swap_ads_in_rationale, primary_x10, pending_marked_confirmed, limit_changed, metric_renamed,
         creative_check_removed, nonsense_rationale, other_brief,  # brief_dropped: a style note since round 4
         test_deleted, test_varies_two_things, varied_also_held,
         test_cost_halved, result_date_moved, test_scope_removed, finding_arms_swapped, fake_test_result, creative_foreign_ad,
         negative_allocation, overspend]

if __name__ == "__main__":
    reqs = data.requests(data.DATA / "marketing_requests.csv")
    rows = {r["case_id"]: {k: (json.loads(v) if k.endswith("_json") else v) for k, v in r.items()}
            for r in csv.DictReader(open(data.ROOT / "output.csv", encoding="utf-8"))}
    bases = [("submitted", q, rows[q["case_id"]]) for q in reqs] + [("rules", q, plan.build(q)) for q in reqs]
    # False positives: the organizers' worked plans are correct answers, so every one must pass.
    sreqs = {q["case_id"]: q for q in data.requests(data.DATA / "sample_marketing_requests.csv")}
    gold = {r["case_id"]: {k: (json.loads(v) if k.endswith("_json") else v) for k, v in r.items()}
            for r in csv.DictReader(open(data.DATA / "sample_output.csv", encoding="utf-8"))}
    wrong = [k for k, p in gold.items() if ev.check_case(sreqs[k], p)[0] == "FAIL"]
    print(f"organizers' worked plans: {len(gold) - len(wrong)}/{len(gold)} pass" + (f" (fail: {wrong})" if wrong else ""))
    clean = [(src, q, p) for src, q, p in bases if ev.check_case(q, p)[0] == "PASS"]
    for src in ("submitted", "rules"):
        print(f"{src}: {sum(s == src for s, _, _ in clean)}/{len(reqs)} pass uncorrupted")
    weak, total, own_weak = 0, [0, 0], 0
    TESTS_BY_NAME = {f.__name__: f for f in TESTS}
    for title, tests in (("Own corruptions", TESTS_BY_NAME), ("Third blind reviewer's corruptions", reviewer_corruptions.C),
                         ("Fourth blind reviewer's corruptions", reviewer_corruptions_round4.C)):
        print(f"\n{title}")
        for name, f in tests.items():
            n = hit = 0
            for src, q, p in clean:
                if src == "rules" and tests is not TESTS_BY_NAME:
                    continue  # written for the submitted file
                bad = copy.deepcopy({k: v for k, v in p.items() if not k.startswith("_")})
                if f(q, bad):
                    n += 1
                    hit += ev.check_case(q, bad)[0] == "FAIL"
            flag = "" if not n or hit >= 0.95 * n else "   <- weak"
            weak += bool(flag)
            own_weak += bool(flag) and tests is TESTS_BY_NAME
            total = [total[0] + hit, total[1] + n]
            print(f"{name:40s} caught {hit}/{n}{flag}")
    print(f"\n{weak} corruption types are caught less than 95% of the time; {total[0]}/{total[1]} corrupted plans caught overall")
    # Gate: a worked plan failing, or one of our own corruption types dropping under 95%, is a regression.
    # The reviewers' sets include known blind spots (listed in the README), so they are reported, not gated.
    sys.exit(1 if wrong or own_weak else 0)
