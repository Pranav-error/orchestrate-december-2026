"""Question-coverage judge: splits each request into its parts and checks that the submitted row answers every one.

Development audit only. It reads output.csv and never changes it.
    python3 code/evaluation/judge.py [case_id ...]
"""
import csv
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import agent  # noqa: E402
import creative  # noqa: E402
import data  # noqa: E402
import llm  # noqa: E402

PROMPT = """You are a strict reviewer of a marketing budget plan. You get the client's request, the records the plan was
built from, and the submitted row. The amounts follow fixed rules; judge the written answer.
1. List every distinct thing the request asks for (a decision, an explanation, a calculation, a test, a cited detail).
2. For each, say whether the row answers it in any column, correctly according to the records.
3. List factual errors: a number, date, ad or claim the records contradict. Quote it and give the right value.
4. List contradictions between columns (allocations, rationale, comparisons, creative).
Do not invent requirements and do not report style preferences. An empty list is a valid result.
Return JSON: {"parts":[{"ask":str,"answered":bool,"missing":str}],"errors":[str],"contradictions":[str]}"""


def judge(q, row):
    creative.USE_LLM = False
    case = agent.Case(q)
    tests = case.get_completed_tests()
    out = {k: (json.loads(v) if k.endswith("_json") else v) for k, v in row.items() if k not in ("evidence_refs_json",)}
    body = json.dumps({"records": json.loads(case.query_performance()), "completed_tests": tests, "submitted_row": out},
                      default=str, ensure_ascii=False)
    try:
        r = llm.openai_client().chat.completions.create(
            model="gpt-5.5", response_format={"type": "json_object"}, max_completion_tokens=10000,
            messages=[{"role": "system", "content": PROMPT}, {"role": "user", "content": body}])
        llm.log("judge", case=q["case_id"], model="gpt-5.5", input_tokens=r.usage.prompt_tokens,
                output_tokens=r.usage.completion_tokens)
        return json.loads(r.choices[0].message.content)
    except Exception as e:  # reported, not hidden
        return {"failed": f"{type(e).__name__}: {str(e)[:200]}"}


def main():
    only = [a for a in sys.argv[1:] if a.startswith("case_")]
    reqs = [q for q in data.requests(data.DATA / "marketing_requests.csv") if not only or q["case_id"] in only]
    rows = {r["case_id"]: r for r in csv.DictReader(open(data.ROOT / "output.csv", encoding="utf-8"))}
    agent.Case(reqs[0])
    with ThreadPoolExecutor(16) as pool:
        res = list(pool.map(lambda q: judge(q, rows[q["case_id"]]), reqs))
    if not only:
        (HERE / "judge.jsonl").write_text("\n".join(json.dumps({"case_id": q["case_id"], **r}, ensure_ascii=False)
                                                    for q, r in zip(reqs, res)) + "\n", encoding="utf-8")
    parts = [p for r in res for p in r.get("parts", [])]
    print("failed", sum("failed" in r for r in res), "| parts answered", sum(p["answered"] for p in parts), "/", len(parts),
          "| fully answered", sum(all(p["answered"] for p in r.get("parts", [])) for r in res), "/", len(res),
          "| with errors", sum(bool(r.get("errors")) for r in res), "| with contradictions", sum(bool(r.get("contradictions")) for r in res))


if __name__ == "__main__":
    main()
