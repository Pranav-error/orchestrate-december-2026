# Campaign budget agent (HackerRank Orchestrate, December 2026)

> Written for the submission. The window closed before it was uploaded, so "submitted" below means the final run's files.

Recommends which ads to fund, where, and how much, for each request in `dataset/marketing_requests.csv`,
plus creative recommendations, completed and proposed A/B comparisons, cited evidence and a rationale.

## Setup and run

```bash
brew install ffmpeg              # or: apt-get install ffmpeg (video frames for the visual checks)
python3 -m venv .venv && .venv/bin/pip install -r code/requirements.txt     # Python 3.10+
cp code/.env.example .env        # add OPENAI_API_KEY (the submitted run used OpenAI gpt-5.5)
.venv/bin/python code/main.py    # writes output.csv, traces, evaluation and usage report (about 15 minutes, about $38)
```

- `code/main.py --sample` runs the 37 sample requests and scores them against `dataset/sample_output.csv`.
- `code/main.py --no-llm` runs the rules without a model and writes `code/runs/rules_output.csv` (with `--sample`,
  `code/runs/sample_rules_output.csv`); it changes no other file. Visual requirements then use the 122 hand-written verdicts in
  `manual_review.json`; without those verdicts 63 allocations would change. The text is the deterministic template, so the
  evaluator fails 50 of its 500 rows (the template does not answer every part of a question, such as what can be claimed or
  where to repeat a test), against 16 for the agent run.
- `code/main.py --replay` rebuilds the submitted plans from the run's saved decisions (no key, no model calls), writes them to
  `code/runs/replay_output.csv` and reports whether they are identical to `output.csv`. With `--report` it also rewrites
  `evaluation/evaluation.md` and `evaluation/usage_report.md` from the shipped traces and call log.
- `BUDGET_USD=38` in front of any command is a hard spending cap: no model call starts once it is reached.
- `code/evaluation/evaluate_plans.py` re-checks an existing `output.csv` and exits with an error if any row fails.
- `code/evaluation/test_evaluator.py` checks the evaluator itself (about 15 minutes). It exits with an error if any of the
  organizers' 37 worked plans fails or if one of our own 21 corruption types is caught less than 95% of the time; the
  reviewers' corruption sets are reported but not gated, because they include the known blind spots listed below.
- A request that states a known constraint in wording the rules do not parse is reported at the start of every run.

The dataset is read from `dataset/` next to `code/` (read-only SQLite connections).

## How it works

| Step | File | What it does |
|---|---|---|
| Retrieve | `data.py` | Scopes for the case, their deliveries, outcome / secondary reports, ad limits, A/B arms, video segments, ad copy and media, campaign brief. |
| Request rules | `rules.py` | Constraints written in the request: shared caps across ads (latest cap effective by `as_of`), minimum confirmed outcomes, signed per-ad unit values, full-block reservations, fixed booking options and bundles, open audits with a provable worst case, the creative a placement requires, test media floors and fees, signed test-slot quotes, conditional follow-up tests, reference extracts. |
| Metrics | `engine.py` | Per (ad, scope): spend, qualifying outcomes and secondary rate from the latest report visible at `as_of`. A report is `pending` when its count is blank, it settles after `as_of`, or its definition says review is still open; dashboard placeholders are ignored. Multiple deliveries of one ad in one scope are pooled. |
| Limits | `engine.py` | Ad limit = latest signed limit effective by `as_of`; preliminary, provisional or superseded limits lose to signed ones, and "not approved" revisions are ignored. |
| Creative gate | `creative.py`, `creative_llm.py` | When a signed ad limit or the request itself states a creative requirement, text rules settle what needs no media (caption-only, played length against a maximum-second slot, copy language, CTA label); a text failure is final. Otherwise, and only for ads that would be funded, a vision model looks at the image, every card of a gallery, or frames from the window that actually played (1 fps, plus 4 fps across the opening second) and decides per ad. Non-compliant ads are not funded. |
| Allocate | `engine.py` | Fundable = eligible scope, confirmed primary metric, secondary limit met, creative gate passed, outcome floor met. Rank by the objective (lowest cost per outcome; most outcomes or net value per dollar), then fill each ad up to min(scope room, ad limit, shared cap, budget). Full-block requests book at most one block: projected outcomes = floor(price / historical spend x historical outcomes), net value = outcomes x (contribution - incentive) - price, and nothing is booked unless it is positive. The rest stays in `unallocated_budget_usd`. |
| Comparisons | `plan.py` | Completed A/B tests visible at `as_of` are reported one result per arm. Deliveries of an arm are pooled only when they ran in the assigned placement; a delivery outside it is named and left out. The assignment audit is included, and the agent states what the test does and does not support. Proposed tests give arms, varied, held fixed, a decision rule, and cost / budget / deadline feasibility when prices and dates are given (result date = start + delivery days + review days). |
| Agent | `agent.py` | A bounded tool-use loop (at most 10 turns; `gpt-5.5` in the submitted run). Tools: `query_performance`, `get_brief`, `get_completed_tests`, `inspect_creative`, `submit_plan`. The model chooses which tools to call, whether the request needs a proposed test, which single creative change to recommend, what a completed test does and does not support (using its assignment audit), and the rationale. It can add a test the rule-based detector missed, but cannot drop one the request explicitly asks for, and it cannot change any amount or remove an ad. Its output follows strict tool schemas and is then validated: funded ads and amounts must be named; the parts of the question it must answer are checked by pattern; numbers must match a tool result or one arithmetic step on them (a guard against invented figures, not a proof of each one); the unit must be the one the request counts; the text may not hedge, use internal wording or contradict the plan; a creative reference must come from the tools; a proposed test must run in an eligible market and may not list the varied element as held fixed. A rejected plan is sent back with the reasons, up to twice, so the agent can correct it; anything that still fails falls back to the deterministic text, and the trace records why. |
| Creative notes | `creative_catalog.json` | Scene timestamps for videos and the visible detail of images, used by `inspect_creative` and the deterministic fallback. **Manual input, a reproducibility risk:** the coding agent wrote these notes during development by viewing the dataset media; they would not cover new media. |

Today's allocation never depends on the proposed test; `unallocated_budget_usd` comes from rollout allocations only.

## Evaluator

`code/evaluation/evaluate_plans.py` recomputes every case from the dataset without importing the engine. FAIL means a rule
in the problem statement or the output contract broke, or a statement is false against the records.

- **Evidence**: every cited source exists, belongs to this request (its placements, or a delivery the request names, or a
  peer ad's record), and was visible at `as_of`; this includes A/B tests and video segment reports. The reports and limits
  behind each funded ad are cited. From the trace, it checks that the agent opened the performance data and any completed
  test it reports.
- **Reasoning**: spend, outcomes, primary metric, secondary rate and limit check recompute for every eligible ad and
  placement, and for every arm of every completed test. Percentages, cents amounts and outcome counts in the prose must
  trace to a record, the request or a cited note, and a cost, rate or count stated for an ad must be that ad's own.
  "Cheaper", "pending/confirmed", "eligible", "meets/misses the limit" and the funded market are checked against the records.
  For completed tests: the stated change must match the test record, the named winner must be the better arm, "within
  noise" must agree with a two-proportion test, and one element cannot be credited when the test changed several.
  Proposed tests need two arms that differ, one change, real controls, a decision rule that moves toward the client's
  objective and keeps the request's limit and its direction, cost and timing when a signed quote prices the test, and must
  not rerun an edit a clean completed test already settled.
- **Decision**: budget, scope caps, ad limits and shared caps hold; indivisible blocks are booked whole and the best passing
  one is chosen; nothing funded misses the limit or a creative requirement; no better placement with room was passed over.
- **Notes, not failures**: this project's own style (restating each amount, citing the brief, notes naming the ad, citing
  rival reports, deliveries and scopes), which the organizers' worked plans do not follow; an outcome difference within
  chance that is not described that way.

The organizers' 37 worked plans all pass. The submitted file gets 484 PASS and 16 FAIL. In all 16 the allocation passes
every check; a sentence or a proposed test is wrong:

- 11 rationales say a cheaper result exists in an ineligible market when none does (case_49, 173, 175, 215, 255, 316, 351,
  372, 447, 484, 608). The agent copied this from the engine's template text, which said it whenever another placement was
  ineligible. The template now says it only when it is true; this changes no submitted row;
- 4 proposed tests rerun an edit that a clean completed test already settled (case_107, 479, 528, 550);
- 1 test cites a moment outside the video (case_391).

They were left as the run wrote them, because `output.csv` is not edited by hand.

`test_evaluator.py` also corrupts passing plans and counts how many the evaluator fails: 22 corruption types of our own and
56 written by two independent reviewers to break earlier versions (`reviewer_corruptions.py`, `reviewer_corruptions_round4.py`,
kept as written). Each earlier version caught few of them (23%, then 2%). The evaluator was then improved against them, so
they now measure regressions, not unseen errors. Latest run: 18,979 of 21,468 corrupted plans
caught (88%); 59 of 77 types are caught at least 95% of the time. Of the 18 below that, three are deliberate: dropping rival
reports, delivery or scope citations is a note, because the organizers' worked plans do not cite them either. The weakest
real ones: "cheaper" changed to "more expensive" (8/63), an invented cause with no number (0/484), a creative timestamp
moved inside the video (0/18), the wrong test winner named (27/50) and rates swapped between two ads (61/134). A fifth
reviewer then wrote 45 more corruption types without seeing these sets; the evaluator caught 81% of those plans, and 92%
after the holes they exposed were fixed (funding an ad with no usable result, status words, superseded citations,
false notes).

Known blind spots: a false statement with no number, ad or market in it passes (for example an invented cause); swapped
rates between two ads stated side by side ("4.6% and 5.68%") are often missed; a creative timestamp moved inside the video
passes. Creative verdicts are compared with `manual_review.json`, the coding agent's own viewing of the media. Two wording
checks (which ads the rationale says to fund, and which parts of a request it must answer) are shared with the agent's
validator in `text_checks.py`, so they are not independent evidence. `evaluation/evaluation.md` has one verdict per case.
`code/evaluation/judge.py` is a development audit that asks a model whether each part of a request was answered; it changes nothing.

## Status of the submitted output.csv

`output.csv` is the unedited result of one full agent run, 2e65aa78 (`python3 code/main.py`, gpt-5.5): 500 of 500 cases
decided by the agent with no fallback, and every visual check made by the model. `manual_review.json` was not read.
`evaluation/agent_traces.jsonl` and `evaluation/usage_report.md` come from that run, and
`evaluation/final_run_calls.jsonl` is its call log.

After the run, the evaluator was rebuilt three times, tests and a constraint-wording warning were added, `--replay` and `--no-llm` stopped writing to the submission files, and shared wording
checks and the price table moved to one place. None of this changes a plan: `--replay` still rebuilds `output.csv` byte for
byte. `evaluation/evaluation.md` and `usage_report.md` were rewritten by `main.py --replay --report` from the run's own
traces and call log; the sample-accuracy table in `evaluation.md` is the one the live run wrote.

Manual input that reaches this output: `creative_catalog.json`, the scene and image notes the coding agent wrote by viewing
the media. It is a reproducibility risk, because it would not cover new media. `evaluation/agent_decisions.jsonl` holds this
run's own decisions; only `--replay` reads it.

## Independent re-solve

`evaluation/independent_check.py` is a separate check on the funding decision. A model gets the request and the raw records
and works out the allocation itself. It is not told the engine's allocation, but it is given the pipeline's creative verdicts,
so it does not check those. It agreed with an earlier version of the plans on 447 of 500 cases. On the samples it matched 36 of 37 worked plans. Its
disagreements on the scored set were investigated one by one; they confirmed the fixed-booking error and exposed the
signed-versus-dashboard error. It is a development audit: its output never enters `output.csv`. The 53 disagreements
are in `evaluation/independent_check.jsonl`:

| cases | why the re-solve differs |
|---|---|
| 22 | the auditor was given no creative verdict for a placement review, so it funded nothing or another ad |
| 20 | "Use the available room in each approved market": the plan also funds a second approved market that has a scope cap but no ad-specific limit; the re-solve left that money unspent |
| 7 | a follow-up test that depends on a settled zero: the auditor gave the leftover budget to the ad awaiting the test; the plan keeps it unallocated and proposes the test |
| 3 | auditor errors: it added the test cost to the rollout (case_50), missed the reference extract (case_131), or funded the test instead of the rollout (case_433) |
| 1 | judgment call: case_643. The Spanish ad fails its worst case; the plan funds the settled English ad in the same placement. Spending nothing is the other defensible reading |

## Model use, cost, reproducibility

- One command (`python3 code/main.py`) regenerates `output.csv`, the traces, the evaluation and the usage report.
  A normal run reads no stored answers. The run's decisions are shipped only so `--replay` can check `output.csv`.
- The submitted run cost $38.12 (1,568 calls). All development runs together cost about $177 at list prices.
- Providers (`PROVIDER` in `.env`; `llm.py` and `agent.py` keep both code paths side by side):
  - `openai` (the submitted run): `gpt-5.5` for the agent loop (`AGENT_MODEL`, default `gpt-5.5`) and for the visual checks, each check
    asked three times with the majority verdict per ad (single answers were noisy: 13/18 on gpt-4.1, 16/18 on
    gpt-5.5, 17/18 with the majority vote on the labelled cases).
  - `anthropic`: Claude Haiku 5.5 for the agent loop, Claude Opus 5.5 for the visual checks (17/18).
  The exact figures for the submitted run are in `evaluation/usage_report.md`.
- Amounts, metrics, test costs and dates come from deterministic code; rationales, test designs, test conclusions and
  creative text are written by the agent. Model output can vary between runs, so the creative
  text, rationale wording, test decisions and the visual verdicts may differ slightly on a rerun; allocations change
  only if a visual verdict flips.
- Without credentials `main.py` stops and points to `--replay` and `--no-llm`.
- Retries: the SDK retries 429 / 5xx / connection errors with backoff; any other failure falls back per case.

Offline regression check: `python3 code/test_engine.py`.

## Sample results and their limits

On the 37 sample requests the run matches the worked plans on allocations, unallocated budget, analyzed and
proposed comparisons (37/37 each) and on every primary and secondary metric value and status (270/270 rows).
A stable hash set aside 8 samples, but this is not a clean held-out test: the worked plan for case_01 was read before
the engine was written, the creative answers for case_30 and case_34 were read while designing the creative step, and
two test-detection fixes came from case_11 and case_30. Treat all 37 samples as development data. The 500 scored cases have no published answers: the evaluator checks rules, not correctness.


## Known limits

- The request rules are patterns written for the wording in this dataset. A reworded request would fall back to the default
  allocation. Each run now warns when a request names a known constraint (shared cap, outcome floor, bundle, block, settled
  zero and others) in wording no pattern matched, but a constraint with no known keyword is still missed.
- Amounts are deterministic by design: apart from visual verdicts, the model does not choose them, and `--no-llm` gives the
  same allocations whenever the visual verdicts agree. It decides whether a creative meets a requirement, designs tests and
  writes the explanation. The model also cannot object to an allocation: `query_performance` shows it the engine's plan, the
  prompt tells it to explain that plan, and the validator rejects text that disputes it. A wrong engine decision would be
  explained, not caught, by the agent; the evaluator and the independent re-solve are the checks on it.
- The traces record each tool call, its input and any validator rejection with reasons, but not the tool outputs or the
  rejected drafts.
- 270 of 500 agent runs called only `query_performance` and `submit_plan`; the brief was opened in 18.
- `ad_limits.remaining_capacity` is not used; it did not bind any funded ad in this dataset.
