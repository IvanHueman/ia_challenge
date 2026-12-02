# Evaluation Report

Reproduce with:

| Run | Command |
|---|---|
| Offline (deterministic, $0) | `uv run python eval/run_eval.py` |
| Live web (DuckDuckGo) | `uv run python eval/run_eval.py --web --stress-n 100 --batch-n 30` |
| Full online | `uv run python eval/run_eval.py --llm --web` (requires `GEMINI_API_KEY`; **not run**, see §5) |

Raw results: `eval/results/report_offline.{json,md}` and `eval/results/report_web.{json,md}`. The as-of date is fixed at 2026-12-02, and the cache is disabled during the eval, so every lookup does real work.

## 1. What is measured and how ground truth was built

| Suite | Ground truth | Measures |
|---|---|---|
| **A. Golden set** (`eval/golden_dataset.json`, 25 cases) | Hand-verified against the raw CSVs: ClientIds, the watchlist rows that belong to the entity, the expected conflicts, and the action under the documented decision matrix | Entity status/ID accuracy, action accuracy, **under-escalations**, short-circuit accuracy, flag precision/recall, conflict recall, confidence calibration, latency, cost |
| **B. Entity-resolution stress** (500 offline / 100 web, seed 7) | Real portfolio names perturbed with casing, accent stripping, suffix re-formatting, suffix removal, punctuation removal and single-character typos. Truth = the ClientId the name came from | Truth recall, false-resolution rate, exact-resolution rate with a state hint, broken down by perturbation |
| **C. Reliability / scale** | — | Batch of 200 real names (errors, throughput, per-stage latency), determinism across two runs, schema round-trip validation, cost per lookup |

The golden cases cover:
- acronyms (PEMEX)
- casing and accents (`petroleos mexicanos sa de cv`)
- trade name → legal name (Volaris → Controladora Vuela)
- a ticker alias (KOF)
- a typo (Deaccero)
- similar names kept apart (FEMSA vs Coca-Cola FEMSA)
- the 7 *orphan* watchlist ids
- critical flags of both kinds: one goes to compliance, the other is declined
- PEP
- resolved flags whose notes contradict their dates
- pure homonyms (Distribuidora Omega, Tecnologías Bajío)
- a shared alias ("Azteca")
- the 20 % portfolio client disambiguated with a state hint
- a net-new company

## 2. Results — golden set

| Metric | Offline | Live web (DDG) |
|---|---|---|
| Errors / schema failures | 0 / 0 | 0 / 0 |
| Entity status accuracy | 1.00 | 1.00 |
| ClientId-set accuracy | 1.00 | 1.00 |
| Recommended-action accuracy | 1.00 | 1.00 |
| **Under-escalations** (action less severe than expected) | **0** | **0** |
| Short-circuit accuracy | 1.00 | 1.00 |
| Binding watchlist flags precision / recall | 1.00 / 1.00 | 1.00 / 1.00 |
| Expected-conflict recall | 1.00 (5/5) | 1.00 |
| Mean confidence | 0.585 | 0.678 |
| Web depth (skipped / light / deep) | 25 / 0 / 0 (web disabled) | 7 / 3 / 15 |
| Latency p50 / p95 | 29 ms / 41 ms | 13.2 s / 23.9 s |
| Determinism (same action, ids and confidence across 2 runs) | 25/25 | 17/25 (actions and ids 25/25; confidence moves with live search results) |

How to read these numbers:
- Confidence goes up with the web (0.585 → 0.678) because `external_corroboration` is 0 when the web is disabled. This is the intended behaviour: the score reports what was actually verified.
- The short-circuit and ambiguity rules skipped the web on 7 of 25 cases (28 %). Those lookups finished in under 50 ms and cost $0.
- Ambiguous and net-new cases get LOW confidence (0.05–0.13) and `REFER_UNDERWRITER`, never a confident-looking profile.

**Caveat:** I wrote the golden labels. Entity and flag labels are objective (they come straight from the data). Action labels encode *my* decision matrix, so 100 % action accuracy shows the policy is implemented as specified, not that the policy is optimal. Three development iterations were needed to get there: a relevance bug for trade-name web hits, a false "ongoing" conflict on "Sin impacto activo", and orphan-id attribution when the query hits the legal name. Each fix came with a regression test.

## 3. Results — entity-resolution stress test

The most important finding comes from profiling the data, not from the agent: **8,469 of 8,565 portfolio ClientIds (98.9 %) share their normalized name with another ClientId**, and each of those ClientIds sits in a different state. A name alone almost never identifies a legal entity in this portfolio.

| Offline, n=500 | Value |
|---|---|
| Truth recall (true id among accepted candidates) | **1.00** |
| **False resolution** (resolved confidently to the wrong id) | **0.00** |
| Name only: resolved exactly / ambiguous-with-truth | 21 / 479 |
| With the client's state as hint: exact resolution | **0.672** |
| With hint: wrong / missed | 0 / 0 |

Exact resolution with a state hint, by perturbation:

| Perturbation | Exact |
|---|---|
| upper | 0.81 |
| no_accents | 0.75 |
| suffix_format | 0.75 |
| identity | 0.74 |
| lower_no_punct | 0.67 |
| typo | 0.47 |
| drop_suffix | 0.43 |

Interpretation:
- The matcher never produced a false merge, across 600 noisy queries in both runs.
- The remaining ambiguity is genuine: the same name in the same state, with the legal form dropped or blurred by a typo.
- The agent refuses to guess in those cases, and passing `--client-id` resolves them.
- Typos and removed legal forms are the weak spots (see the README "With more time" list).

## 4. Reliability and scale (batch of 200 real names, 4 workers, offline)

| Measure | Value |
|---|---|
| Errors | 0 |
| Throughput | 98 lookups/s (2.0 s total) |
| Agent initialization | 0.2 s (DuckDB cached; first build ≈ 4 s) |
| Stage latency p50 / p95 | resolve 20 / 29 ms · watchlist 12 / 25 ms · portfolio+claims ≤ 47 ms |
| Status mix | 176 AMBIGUOUS, 24 RESOLVED (consistent with the 98.9 % homonym rate) |

Live web batch (30 names): 0 errors in 17.5 s. Most names were ambiguous, so no web call was made for them.

Failure handling is covered by tests:
- a provider exception is recorded in `web.error`, external corroboration drops to 0.0, and the lookup still returns
- one failing company in a batch does not stop the others
- an LLM failure or malformed JSON falls back to the deterministic template

## 5. Cost per lookup

| Mode | Measured | Projected |
|---|---|---|
| Offline / DuckDuckGo, no LLM | **$0.000** | — |
| Gemini 2.5 Flash + DuckDuckGo | n/a | **$0.0017** |
| Gemini 2.5 Flash + Tavily basic | n/a | **$0.0070** (≈ $7 per 1,000 lookups) |

How the projection was built:
- Token counts come from the real evidence prompts of the 55 profiles in the web run: ≈1.4k tokens in and ≈0.5k out per lookup, plus ≈0.75k for a tie-break when one fires.
- They are priced at the list prices in `.env.example`.
- The average was 0.65 web queries per lookup, because the short-circuit and ambiguity rules skip the web.
- Cached repeats cost $0.

**Honest limitation:** no Gemini or Tavily key was available in the build environment, so the LLM path (`GeminiLLM`) was not exercised end-to-end in this report. LLM token costs are projections, not measurements. Running `eval/run_eval.py --llm --web` with keys produces measured numbers in the same format; `trace.llm_tokens_*` and `est_cost_usd` are filled from Gemini's `usage_metadata`.
