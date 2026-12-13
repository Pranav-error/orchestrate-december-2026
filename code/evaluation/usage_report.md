# Usage report (run 2e65aa78)

| provider | model | calls | input tokens | output tokens | total tokens | tokens / request | est. cost (USD) | cost / request |
|---|---|---|---|---|---|---|---|---|
| openai | gpt-5.5 | 1568 | 3732744 | 648626 | 4381370 | 8763 | 38.1225 | 0.07625 |
| **overall** | | 1568 | 3732744 | 648626 | 4381370 | 8763 | 38.1225 | 0.07625 |

The same command also scores the 37 sample requests for the accuracy table. Their 90 agent calls (278,687 tokens, $2.13) are included above. Without them, the 500 scored requests took 1,478 calls, 8,205 tokens and $0.0720 per request ($36.00 in total).

500 requests. Model calls that failed before a response carry no tokens and are not counted.
Prices used (USD per million tokens, input/output): {'gpt-5.5': (5.0, 30.0), 'gpt-4.1-mini': (0.4, 1.6), 'gpt-4.1': (2.0, 8.0), 'claude-opus-5-5': (4.0, 20.0), 'claude-sonnet-5-5': (2.0, 10.0), 'claude-haiku-5-5': (0.1, 0.5)}.

Provider: openai. The agent loop runs on gpt-5.5; visual creative checks run on gpt-5.5 (three calls per case that needs one, majority verdict). Amounts, metrics, test costs and dates come from deterministic code; rationales, test designs, test conclusions and creative text are written by the agent. Prices are the provider's list prices per million tokens, without cached-input discounts.
