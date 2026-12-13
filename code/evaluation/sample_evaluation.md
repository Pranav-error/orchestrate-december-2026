# Evaluation (sample requests)

`evaluate_plans.py` checks every case from evidence retrieval to the decision. It re-reads the dataset
independently of the engine. FAIL means a hard rule broke; notes are softer issues.

## Against the worked sample plans

All 37 samples were used during development, so this is development accuracy, not a held-out score.

| field | accuracy |
|---|---|
| allocations (ad, scope, amount): status accuracy | 37/37 (100.0%) |
| allocations in the same order (sequence accuracy) | 36/37 (97.3%) |
| unallocated_budget_usd | 37/37 (100.0%) |
| decision_metrics rows present | 270/270 (100.0%) |
| primary value | 270/270 (100.0%) |
| primary status | 270/270 (100.0%) |
| secondary value | 270/270 (100.0%) |
| secondary status | 270/270 (100.0%) |
| secondary meets_limit | 270/270 (100.0%) |
| analyzed comparisons | 37/37 (100.0%) |
| proposed test present | 37/37 (100.0%) |
| creative recommendation present | 37/37 (100.0%) |
| creative recommendation on the same ad | 6/7 (85.7%) |
| proposed test estimated_cost_usd | 2/2 (100.0%) |
| proposed test available_for_test_usd | 2/2 (100.0%) |
| proposed test fits_budget | 2/2 (100.0%) |
| evidence refs: recall | 727/752 (96.7%) |
| evidence refs: precision | 727/813 (89.4%) |

## Agent behaviour

- Plans submitted by the agent: 37/37; the rest used the deterministic plan.
- Tool calls: submit_plan 38, query_performance 37, inspect_creative 26, get_completed_tests 2, get_brief 2.
- Test decision agrees with the rule-based detector in 37/37 cases. Where they differ, a test is proposed if either asks for one: the agent can add a test the rules missed but cannot drop one the request explicitly asks for.
- Plans the validator sent back and the agent corrected: 1.
- Fallbacks (the validator rejected a model output and the deterministic version was used): none.

## Own test cases (`code/test_engine.py`, offline)

1. Sample allocations: all 37 worked plans reproduced by the rules path.
2. Full-block reservation (case_59): floor(135 / 1,024.20 x 160) = 21 orders, x (9.20 - 0.55) - 135 = 46.65; ad_101 booked.
3. Shared cap across two ads (case_82): allocations sum to the $110 cap effective at the cutoff, not the $125 budget.
4. Test-slot timing (ad-limit_698): standard slot settles 2026-02-26, accelerated 2026-02-25.
5. Confirmed zero (case_55): a settled zero count is reported as 0, not null.
6. Fixed booking options (case_293, 442), open audit worst case (642, 643), signed count over dashboard (323).
7. Request-stated creative (case_132, 516) and storefront address with and without the signed crop (638, 639).
8. Completed-test pooling: clean roster pooled (case_457), out-of-placement refill excluded (case_52).
9. Creative timestamp (case_394): the video-opening recommendation cites 00:04 and a video-segment report.

## Failures found and fixes during development (written by hand, not computed)

| failure | how it was found | fix |
|---|---|---|
| A scope could fund only one ad, so a capped ad left scope room unused | 2 sample allocation misses | fill each scope across ads up to its cap |
| Preliminary or superseded limits beat signed ones | limit audit on the scored set | signed limits win over provisional ones |
| Confirmed zero outcome counts written as null | judge review of case_55 | settled zeros are 0 |
| Test-slot pricing phrasings not recognised | 2 sample cost fields wrong | parser covers "for each arm" and "-per-arm minimum" |
| The model demanded a signed document inside the artwork | gate evidence review, 15 cases | prompt states that the requirement text is the approval |
| Multi-image galleries sent as "no media" | case_303 review | galleries sent card by card |
| One frame per second missed "first second" rules | case_237, consistent Opus disagreement | the opening second sampled at 4 fps |
| Sonnet 5.5 flipped verdicts between runs (6/7, then 4/7) | repeated runs on 7 labelled cases | visual checks moved to Opus 5.5 |
| Hand-written verdicts overrode the model | September feedback on overrides | removed; kept only as evaluation labels |
| Shipped response cache made reruns depend on stored answers | September feedback on pre-filled caches | cache is per run and not shipped |
| Opus read "visible in the window" as "in every frame" and treated text printed in the image as a caption | full-run review of cases funding nothing (case_391, case_625) | prompt defines both; 12/13 labelled cases then correct, mirror cases unchanged |
| The agent excluded an ad in every scope for a one-scope metric failure | sample case_01 regression | agent can no longer remove ads; funding stays deterministic |
| The agent dropped tests the request asked for (cost and deadline fields lost) | 48 disagreements with the rule detector, judged case by case | the agent can add a test, never drop one the request asks for |
| Rationale validator rejected correct arithmetic (sums, complements, ratios) and missed hedging | 16 of 37 sample rationales rejected; case_25 hedged | accepts one-step arithmetic on tool numbers; requires every funded ad and amount; rejects hedging |
| 19 agent runs crashed (a Python set in the request; a creative sent as a JSON string) | first full agent run | serialisation and parse guards |
| Tool output clipped signed notes at 220 characters, so the agent called a priced test "unpriceable" | spot check of case_138 rationale | full note text, and the engine's priced test shown to the agent |
| A failed run (API credit ran out) overwrote a good output.csv | 388 of 500 cases fell back | runs with more than 5% API failures abort without writing; every full run backs up the previous file |
| Arms spanning two deliveries were listed twice, and the assignment audit was never used | review of case_52 and case_457 | deliveries pool only inside the assigned placement; others are named and excluded; the agent states what the test supports |
| gpt-4.1 visual verdicts were weak (13/18) and gpt-5.5 varied by one case between runs (16/18) | 18 labelled requirement cases | gpt-5.5 with a majority of three answers (17/18) |
| gpt-4.1-mini skipped or miscalculated parts of the question (case_04, 25, 28) | side-by-side read against the worked plans | agent moved to gpt-5.5 |
| The creative named in the request ("must use AirPods Max 2 creative") was never read; 10 of 20 tied cases funded the wrong ad | reading every request sentence no rule parsed | request-stated creative conditions go through the same visual check; 22/22 agree with a manual reading |
| Fixed booking options were treated as open budgets (case_293, 442) | agent text mentioned a bundle the engine had no rule for; independent re-solve confirmed | options are enumerated whole, with combined and per-market limits |
| An open audit with a provable worst case was treated as pending (case_642) | same sentence review | unresolved items count against the limit; funded only if the worst case passes |
| A later operational dashboard export replaced the signed count (case_323) | independent re-solve | dashboard exports never replace signed counts |
| 285 of 500 rationales used internal wording | read-through of the first gpt-5.5 run | plain-language rule, and rejected plans go back to the agent with reasons |
| A signed note saying a silver render "is not approved" was dropped as if the note itself were unapproved (case_93) | blind review by a fresh reviewer | the filter matches only the finance phrase "not approved for the current booking" |
| 78 rationales said "fulfilled order" for demos, downloads and app opens | blind review and coverage judge | prompt, validator and evaluator check the unit the request counts |
| Proposed tests misstated the current creative, used a banned arm, or ran in an ineligible market | blind review | the agent designs the test; the validator checks the market, the arms and what is held fixed |
| This evaluator passed a plan that funded nothing and a nonsense rationale | blind review, by corrupting output.csv | rebuilt with its own recomputation; `test_evaluator.py` measures what it catches |
| A failed visual check funded the ad anyway | blind review, by stubbing the model | the check fails closed, and failures count toward the abort threshold |

**35 PASS, 2 FAIL** of 37 cases.

## Verdict per case

| case_id | verdict | reason | steps checked |
|---|---|---|---|
| case_01 | PASS | ad_13@scope_29 $110, ad_12@scope_110 $55; within eligibility, caps, budget and the secondary limit | evidence: 19 refs at cutoff 2026-06-05; reasoning: 4 metric rows, 2 comparisons; decision: 2 allocations, $15 unallocated; agent: query_performance > get_completed_tests > inspect_creative > submit_plan |
| case_02 | PASS | ad_05@scope_54 $77, ad_04@scope_40 $77; within eligibility, caps, budget and the secondary limit | evidence: 27 refs at cutoff 2026-01-17; reasoning: 10 metric rows, 0 comparisons; decision: 2 allocations, $17 unallocated; agent: query_performance > submit_plan |
| case_03 | PASS | ad_06@scope_76 $73; within eligibility, caps, budget and the secondary limit | evidence: 26 refs at cutoff 2026-12-11; reasoning: 10 metric rows, 0 comparisons; decision: 1 allocations, $112 unallocated; agent: query_performance > submit_plan |
| case_04 | PASS | ad_16@scope_69 $81; within eligibility, caps, budget and the secondary limit | evidence: 26 refs at cutoff 2026-05-26; reasoning: 10 metric rows, 0 comparisons; decision: 1 allocations, $84 unallocated; agent: query_performance > submit_plan |
| case_05 | PASS | ad_21@scope_117 $87, ad_23@scope_88 $74; within eligibility, caps, budget and the secondary limit | evidence: 27 refs at cutoff 2026-12-07; reasoning: 10 metric rows, 0 comparisons; decision: 2 allocations, $21 unallocated; agent: query_performance > submit_plan |
| case_06 | PASS | ad_27@scope_02 $74, ad_27@scope_104 $86; within eligibility, caps, budget and the secondary limit | evidence: 24 refs at cutoff 2026-02-04; reasoning: 8 metric rows, 0 comparisons; decision: 2 allocations, $0 unallocated; agent: query_performance > submit_plan |
| case_07 | PASS | ad_31@scope_92 $65, ad_28@scope_48 $78; within eligibility, caps, budget and the secondary limit | evidence: 24 refs at cutoff 2026-03-10; reasoning: 8 metric rows, 0 comparisons; decision: 2 allocations, $57 unallocated; agent: query_performance > submit_plan |
| case_08 | PASS | ad_36@scope_119 $82; within eligibility, caps, budget and the secondary limit | evidence: 26 refs at cutoff 2026-05-07; reasoning: 10 metric rows, 0 comparisons; decision: 1 allocations, $49 unallocated; agent: query_performance > submit_plan |
| case_09 | PASS | ad_38@scope_118 $98, ad_40@scope_90 $66; within eligibility, caps, budget and the secondary limit | evidence: 25 refs at cutoff 2026-11-07; reasoning: 8 metric rows, 0 comparisons; decision: 2 allocations, $36 unallocated; agent: query_performance > inspect_creative > inspect_creative > submit_plan |
| case_10 | PASS | ad_41@scope_42 $103, ad_41@scope_36 $74; within eligibility, caps, budget and the secondary limit | evidence: 24 refs at cutoff 2026-03-21; reasoning: 8 metric rows, 0 comparisons; decision: 2 allocations, $0 unallocated; agent: query_performance > inspect_creative > submit_plan |
| case_11 | PASS | ad_47@scope_17 $78, ad_48@scope_96 $66; within eligibility, caps, budget and the secondary limit | evidence: 24 refs at cutoff 2026-08-07; reasoning: 8 metric rows, 0 comparisons; decision: 2 allocations, $56 unallocated; agent: query_performance > submit_plan |
| case_12 | PASS | ad_53@scope_101 $75, ad_53@scope_46 $50; within eligibility, caps, budget and the secondary limit | evidence: 23 refs at cutoff 2026-12-16; reasoning: 8 metric rows, 0 comparisons; decision: 2 allocations, $0 unallocated; agent: query_performance > submit_plan |
| case_13 | PASS | nothing funded; within eligibility, caps, budget and the secondary limit | evidence: 20 refs at cutoff 2026-01-19; reasoning: 8 metric rows, 0 comparisons; decision: 0 allocations, $200 unallocated; agent: query_performance > get_brief > submit_plan |
| case_14 | PASS | ad_59@scope_57 $69, ad_60@scope_14 $88; within eligibility, caps, budget and the secondary limit | evidence: 29 refs at cutoff 2026-04-01; reasoning: 10 metric rows, 0 comparisons; decision: 2 allocations, $3 unallocated; agent: query_performance > submit_plan |
| case_15 | PASS | ad_63@scope_99 $70; within eligibility, caps, budget and the secondary limit | evidence: 21 refs at cutoff 2026-09-20; reasoning: 8 metric rows, 0 comparisons; decision: 1 allocations, $101 unallocated; agent: query_performance > submit_plan |
| case_16 | FAIL | the rationale gives no figure from the records beyond the amounts | evidence: 28 refs at cutoff 2026-12-17; reasoning: 8 metric rows, 0 comparisons; decision: 3 allocations, $36 unallocated; agent: query_performance > submit_plan |
| case_17 | PASS | ad_73@scope_114 $69, ad_71@scope_63 $59; within eligibility, caps, budget and the secondary limit | evidence: 29 refs at cutoff 2026-05-10; reasoning: 8 metric rows, 0 comparisons; decision: 2 allocations, $0 unallocated; agent: query_performance > inspect_creative > inspect_creative > inspect_creative > inspect_creative > submit_plan |
| case_18 | PASS | ad_76@scope_12 $78, ad_75@scope_122 $68; within eligibility, caps, budget and the secondary limit | evidence: 23 refs at cutoff 2026-04-13; reasoning: 8 metric rows, 0 comparisons; decision: 2 allocations, $54 unallocated; agent: query_performance > submit_plan |
| case_19 | PASS | ad_82@scope_74 $81; within eligibility, caps, budget and the secondary limit | evidence: 22 refs at cutoff 2026-07-07; reasoning: 8 metric rows, 0 comparisons; decision: 1 allocations, $101 unallocated; agent: query_performance > submit_plan |
| case_20 | PASS | ad_87@scope_34 $94, ad_87@scope_09 $74; within eligibility, caps, budget and the secondary limit | evidence: 28 refs at cutoff 2026-11-27; reasoning: 10 metric rows, 0 comparisons; decision: 2 allocations, $23 unallocated; agent: query_performance > submit_plan |
| case_21 | PASS | ad_92@scope_68 $99, ad_94@scope_08 $55; within eligibility, caps, budget and the secondary limit | evidence: 24 refs at cutoff 2026-09-30; reasoning: 8 metric rows, 0 comparisons; decision: 2 allocations, $0 unallocated; agent: query_performance > submit_plan |
| case_22 | PASS | ad_99@scope_23 $78, ad_100@scope_109 $78; within eligibility, caps, budget and the secondary limit | evidence: 24 refs at cutoff 2026-10-16; reasoning: 8 metric rows, 0 comparisons; decision: 2 allocations, $44 unallocated; agent: query_performance > submit_plan |
| case_23 | PASS | ad_103@scope_59 $77; within eligibility, caps, budget and the secondary limit | evidence: 26 refs at cutoff 2026-07-19; reasoning: 10 metric rows, 0 comparisons; decision: 1 allocations, $60 unallocated; agent: query_performance > submit_plan |
| case_24 | PASS | ad_107@scope_38 $84, ad_108@scope_66 $93; within eligibility, caps, budget and the secondary limit | evidence: 23 refs at cutoff 2026-10-08; reasoning: 8 metric rows, 0 comparisons; decision: 2 allocations, $0 unallocated; agent: query_performance > submit_plan |
| case_25 | PASS | ad_113@scope_94 $65; within eligibility, caps, budget and the secondary limit | evidence: 21 refs at cutoff 2026-02-15; reasoning: 8 metric rows, 0 comparisons; decision: 1 allocations, $106 unallocated; agent: query_performance > submit_plan |
| case_26 | PASS | ad_120@scope_70 $25, ad_120@scope_113 $87, ad_117@scope_70 $50; within eligibility, caps, budget and the secondary limit | evidence: 27 refs at cutoff 2026-07-23; reasoning: 8 metric rows, 0 comparisons; decision: 3 allocations, $0 unallocated; agent: query_performance > submit_plan |
| case_27 | PASS | ad_124@scope_26 $84, ad_123@scope_07 $86; within eligibility, caps, budget and the secondary limit | evidence: 22 refs at cutoff 2026-06-27; reasoning: 8 metric rows, 0 comparisons; decision: 2 allocations, $27 unallocated; agent: query_performance > submit_plan |
| case_28 | PASS | ad_127@scope_81 $76, ad_128@scope_22 $78; within eligibility, caps, budget and the secondary limit | evidence: 23 refs at cutoff 2026-05-18; reasoning: 8 metric rows, 0 comparisons; decision: 2 allocations, $23 unallocated; agent: query_performance > submit_plan |
| case_29 | PASS | ad_132@scope_55 $96; within eligibility, caps, budget and the secondary limit | evidence: 22 refs at cutoff 2026-09-08; reasoning: 8 metric rows, 0 comparisons; decision: 1 allocations, $49 unallocated; agent: query_performance > submit_plan |
| case_30 | PASS | ad_135@scope_71 $71, ad_137@scope_27 $81; within eligibility, caps, budget and the secondary limit | evidence: 25 refs at cutoff 2026-10-21; reasoning: 8 metric rows, 1 comparisons; decision: 2 allocations, $36 unallocated; agent: query_performance > inspect_creative > submit_plan > submit_plan |
| case_31 | PASS | ad_139@scope_82 $79, ad_139@scope_61 $72; within eligibility, caps, budget and the secondary limit | evidence: 23 refs at cutoff 2026-11-26; reasoning: 8 metric rows, 0 comparisons; decision: 2 allocations, $0 unallocated; agent: query_performance > submit_plan |
| case_32 | PASS | ad_102@scope_123 $40; within eligibility, caps, budget and the secondary limit | evidence: 10 refs at cutoff 2026-07-12; reasoning: 2 metric rows, 2 comparisons; decision: 1 allocations, $0 unallocated; agent: query_performance > get_completed_tests > inspect_creative > inspect_creative > submit_plan |
| case_33 | PASS | ad_85@scope_124 $50; within eligibility, caps, budget and the secondary limit | evidence: 7 refs at cutoff 2026-11-18; reasoning: 1 metric rows, 1 comparisons; decision: 1 allocations, $0 unallocated; agent: query_performance > get_brief > inspect_creative > inspect_creative > inspect_creative > inspect_creative > inspect_creative > inspect_creative > inspect_creative > inspect_creative > inspect_creative > inspect_creative > inspect_creative > inspect_creative > submit_plan |
| case_34 | FAIL | rationale does not say that nothing is funded | evidence: 7 refs at cutoff 2026-06-15; reasoning: 1 metric rows, 1 comparisons; decision: 0 allocations, $0 unallocated; agent: query_performance > inspect_creative > submit_plan |
| case_35 | PASS | ad_76@scope_126 $50; within eligibility, caps, budget and the secondary limit | evidence: 12 refs at cutoff 2026-04-15; reasoning: 2 metric rows, 0 comparisons; decision: 1 allocations, $20 unallocated; agent: query_performance > submit_plan |
| case_636 | PASS | ad_139@scope_327 $90; within eligibility, caps, budget and the secondary limit | evidence: 11 refs at cutoff 2026-11-22; reasoning: 2 metric rows, 1 comparisons; decision: 1 allocations, $60 unallocated; agent: query_performance > inspect_creative > submit_plan |
| case_637 | PASS | ad_139@scope_328 $120; within eligibility, caps, budget and the secondary limit | evidence: 11 refs at cutoff 2026-11-22; reasoning: 2 metric rows, 1 comparisons; decision: 1 allocations, $30 unallocated; agent: query_performance > inspect_creative > submit_plan |
