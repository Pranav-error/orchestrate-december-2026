# Campaign budget agent

**My solution to HackerRank Orchestrate, December 2026: "Are the Campaigns Working?"**

A marketing agency has 30 client campaigns and a fixed budget for each request. This agent decides which ads to fund, where
to run them and how much to spend. It also says what to change or test next, and cites the records behind each decision.

> **Status:** the submission window closed before I uploaded this, so it has no official score. Every result below comes
> from my own checks. The original challenge text is in [CHALLENGE.md](./CHALLENGE.md), and the full contract is in
> [problem_statement.md](./problem_statement.md).

## Contents

- [Results](#results)
- [Example](#example)
- [Quick start](#quick-start)
- [How it works](#how-it-works)
- [Funding rules](#funding-rules)
- [Evaluator](#evaluator)
- [Review rounds](#review-rounds)
- [Known limits](#known-limits)
- [What I would do differently](#what-i-would-do-differently)
- [Repository map](#repository-map)

## Results

| Measure | Result |
|---|---|
| Scored requests answered | 500 of 500, all decided by the agent, no fallbacks |
| My evaluator on those plans | 484 pass, 16 fail |
| Allocations matching the organizers' worked plans | 37 of 37 |
| Primary and secondary metric values on those samples | 270 of 270 rows |
| Final run | 1,568 `gpt-5.5` calls, 4.38M tokens, $38.12 |
| All development runs | about $177 at list prices |

- **The samples are development data, not a held-out test.** I used all 37 while building.
- **The 500 scored requests have no published answers.** My evaluator checks rules and facts. It can't prove a plan is the
  one the organizers wanted.
- **In all 16 failures the budget split passes every check.** A sentence or a proposed test is wrong. I left them as the run
  wrote them, because `output.csv` is never edited by hand.

| Failures | What is wrong |
|---|---|
| 11 | The text says a cheaper result exists in a market that isn't eligible, when none does |
| 4 | The proposed test repeats an edit that a clean test already settled |
| 1 | The proposed test cites a moment outside the video |

## Example

**Request (`case_580`):** "Which creative earns the next $160 when the client is optimizing for fulfilled first grocery orders
and caps the substitution rate at 10%?"

| Ad | Spend | Orders | Cost per order | Substitution rate | Within 10%? |
|---|---|---|---|---|---|
| `ad_81` | $1,198.68 | 204 | $5.88 | 11% | No |
| `ad_82` | $1,198.68 | 144 | $8.32 | 8% | Yes |

**Decision:** all $160 goes to `ad_82` in Atlanta.

**Agent's rationale:**

> Put the next $160 into ad_82 in Atlanta. It earns fulfilled first grocery orders at $8.32 each and keeps substitutions at
> 8%, within the 10% cap. Do not fund ad_81 in Atlanta for this buy: its $5.88 fulfilled-order cost is lower, but its 11%
> substitution rate misses the client's cap. Chicago is not eligible for this booking.

The cheapest ad loses because it breaks the limit the client wants to protect.

## Quick start

You need Python 3.10 or later. Without an API key you can rebuild and check every plan:

```bash
git clone https://github.com/Pranav-error/orchestrate-december-2026.git
cd orchestrate-december-2026
python3 -m venv .venv && .venv/bin/pip install -r code/requirements.txt

.venv/bin/python code/main.py --replay                  # rebuild the plans and compare with output.csv
.venv/bin/python code/evaluation/evaluate_plans.py      # re-check all 500 plans
.venv/bin/python code/test_engine.py                    # offline engine tests
```

`evaluate_plans.py` reports the 16 known failures, so it exits with an error code. That is expected.

For a new run with the model, you also need `ffmpeg` and an OpenAI key:

```bash
brew install ffmpeg                  # or: apt-get install ffmpeg
cp code/.env.example .env            # then add OPENAI_API_KEY
BUDGET_USD=40 .venv/bin/python code/main.py
```

**A full run costs about $38, takes about 15 minutes and overwrites `output.csv`.** `BUDGET_USD` is a hard cap: no model call
starts once it is reached.

| Command | Needs a key | What it does |
|---|---|---|
| `code/main.py` | Yes | Full run: plans, traces, evaluation and usage report |
| `code/main.py --sample` | Yes | Runs the 37 samples and scores them |
| `code/main.py --replay` | No | Rebuilds the plans from saved agent decisions and compares them with `output.csv` |
| `code/main.py --no-llm` | No | Rules only, with template text; 450 of 500 pass |
| `code/evaluation/evaluate_plans.py` | No | Checks an existing `output.csv` |
| `code/evaluation/test_evaluator.py` | No | Corrupts good plans to test the evaluator; about 15 minutes |

## How it works

```mermaid
flowchart TD
    A[Request] --> B[Retrieve records visible at the cutoff date]
    B --> C[Read the rules written in the request]
    C --> D[Compute metrics for each ad and placement]
    D --> E{Eligible, confirmed and within the limit?}
    E -- No --> X[Not funded]
    E -- Yes --> F{Creative meets the placement's requirement?}
    F -- No --> X
    F -- Yes --> G[Rank ads and split the budget]
    G --> H[Agent opens evidence, designs tests, writes the rationale]
    H --> I{Validator}
    I -- Rejected, up to 2 retries --> H
    I -- Accepted --> J[output.csv]
    J --> K[Evaluator recomputes from the raw records]
```

**Code decides the money.** Metrics, eligibility, caps, limits, allocations, test costs and dates are deterministic. One rule
produces the plan, so every column agrees with it and the same inputs give the same amounts.

**The model decides what needs judgment:**

- **Visual checks.** When a placement requires something visible, such as the product in the first second, `gpt-5.5` looks at
  the image or the video frames that actually played. It is asked three times and the majority wins. A failed check removes
  the ad from funding.
- **Evidence.** The agent chooses which tools to call: performance data, brief, completed tests and creative notes.
- **Tests and creative.** It decides whether a follow-up test is needed, designs it, and recommends one creative change.
- **Writing.** It explains the plan and what each completed test does and doesn't support.

**A validator reads every answer.** Funded ads and amounts must be named, numbers must trace to a tool result, and a proposed
test must change something real in an eligible market. A rejected answer goes back with the reasons, up to twice. After that, the
deterministic text is used. In the final run 32 plans were corrected this way and none fell back.

## Funding rules

1. **Only evidence visible at `as_of` counts.** The latest report by that date wins. Blank counts, unsettled windows and open
   reviews are pending, not zero.
2. **An ad can be funded only if** its placement is eligible, its primary result is settled, it meets the client's secondary
   limit, and it passes any creative requirement.
3. **Signed limits beat drafts.** Preliminary, provisional and superseded limits are ignored, even when dated later.
4. **Ads are ranked by the client's goal:** lowest cost per outcome, most outcomes, or most net value.
5. **Each ad is filled in rank order** up to the smallest of the placement cap, ad limit, shared cap and remaining budget.
6. **Full-block bookings are all or nothing.** At most one block is booked, and only if its projected net value is positive.
7. **Money without support stays unallocated.** Proposed tests never change today's split.

## Evaluator

`evaluate_plans.py` recomputes every case from the dataset without importing the engine.

- **Evidence:** every cited record exists, belongs to the request and was visible at the cutoff.
- **Reasoning:** metrics recompute, figures in the text belong to the right ad, and test claims match the test records.
- **Decision:** budgets, caps and limits hold, and no better eligible placement was passed over.

The evaluator is tested too:

| Test | Result |
|---|---|
| Organizers' worked plans accepted | 37 of 37 |
| Deliberately corrupted plans caught | 18,979 of 21,468 (88%) |
| A later reviewer's 45 new corruption types, before I fixed the gaps they found | 81% |
| The same types after the fixes | 92% |

The evaluator was tuned against these corruptions, so only the 81% reflects errors it hadn't seen. It shares two wording
checks with the agent's validator. [One verdict per case](./code/evaluation/evaluation.md) is in the evaluation report.

## Review rounds

Fresh AI reviewers with no access to the development chat scored the work in five rounds. These are not official scores. My
target was 8 out of 10 in each area.

| Round | Output | Code | Evaluation | Transcript | Main finding |
|---|---|---|---|---|---|
| 1 | 7 | 6 | 3 | 3 | Two wrong allocations, and a visual check that passed on error |
| 2 | 8 | 4 | 2 | 5 | The evaluator missed 21 of 22 corruptions |
| 3 | 8 | 6 | 4 | 6 | No wrong funding decision, but about 40 rows with weak or false text |
| 4 | - | 6 | 5 | 6 | The evaluator rejected all 37 of the organizers' own plans |
| 5 | - | 7 | 6 | 6 | A funded ad with no usable result could pass the evaluator |

Only output reached the target. Rounds 4 and 5 did not score output, and the fixes after round 5 were not scored again. The
reviewer's instructions changed slightly between rounds, so small differences mean little.

## Known limits

- **Request rules are fitted to this dataset.** They are text patterns. The program warns about known constraints in wording it
  can't parse, but it misses constraints it has no keyword for.
- **The agent can't object to an amount.** It explains the engine's plan, so it would explain a wrong one too.
- **Scene notes are manual.** `creative_catalog.json` was written during development by viewing the media. It won't cover new
  ads.
- **Some false sentences pass the evaluator,** mainly invented causes with no number, ad or market in them.
- **Retrieval is often shallow.** In 270 of 500 cases the agent only queried performance and submitted. It opened the campaign
  brief in 18.
- **Traces are partial.** They record tool calls and rejections, but not tool outputs or rejected drafts.
- **New runs can differ.** Wording, test designs and visual verdicts may change. Amounts change only if a visual verdict does.

## What I would do differently

1. Upload a valid version in the first hours, then improve it if the rules allow.
2. Build the evaluator before the agent, and check it against the organizers' worked plans on day one.
3. Re-solve every case from the raw records early. That exposed errors that a perfect sample score had hidden.
4. Let the agent flag disagreement with the engine, so a second check can look at it.
5. Set the spending cap before the first model call.

## Repository map

| Path | Contents |
|---|---|
| [`output.csv`](./output.csv) | The 500 plans from the final run |
| [`code/README.md`](./code/README.md) | Technical write-up: every step, evaluator detail, cost and reproducibility |
| [`code/main.py`](./code/main.py) | Entry point for every mode |
| [`code/data.py`](./code/data.py), [`rules.py`](./code/rules.py), [`engine.py`](./code/engine.py) | Retrieval, request rules, metrics and allocation |
| [`code/creative.py`](./code/creative.py), [`creative_llm.py`](./code/creative_llm.py) | Creative requirements and visual checks |
| [`code/agent.py`](./code/agent.py), [`plan.py`](./code/plan.py), [`llm.py`](./code/llm.py) | Agent loop and validator, output columns, model calls and cost |
| [`code/evaluation/`](./code/evaluation/) | Evaluator, its self-test, per-case verdicts, traces and [usage report](./code/evaluation/usage_report.md) |
| [`dataset/`](./dataset/) | The organizers' data: requests, reports, briefs and media |
| [`CHALLENGE.md`](./CHALLENGE.md), [`problem_statement.md`](./problem_statement.md) | The organizers' challenge text |

The challenge, its text and the dataset are HackerRank's. The solution is in `code/` and `output.csv`.
