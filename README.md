# Underwriting Intelligence Agent — Mexico P&C Portfolio

You give it a company name, as an underwriter would type it. It returns a **structured, auditable underwriting profile** with these sections:

- who the company is
- the history of our relationship with it
- how it has performed as a client
- which compliance / risk flags it carries
- what the public web says about it

It also returns a deterministic **recommended action** with a **confidence score**, and lists every conflict and every piece of missing information.

Sources are queried in a fixed order: internal databases (DuckDB over the three CSVs) first, then web research whose depth depends on the case. An LLM writes the narrative and breaks entity-resolution ties. It is optional: the agent runs end-to-end offline with no API keys.

```
uv sync --extra dev
uv run uw-agent lookup "PEMEX"
```

---

## 1. Setup

Requirements: Python ≥ 3.11 and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/IvanHueman/ia_challenge.git && cd ia_challenge
uv sync --extra dev          # creates .venv from pyproject.toml / uv.lock
cp .env.example .env         # optional: add GEMINI_API_KEY / TAVILY_API_KEY
```

The three CSVs live in `data/`. On first use they are loaded into `.cache/portfolio.duckdb`, which takes about 4 s. The database is rebuilt automatically when a CSV changes (size+mtime fingerprint, atomic swap).

| Variable | Default | Effect |
|---|---|---|
| `LLM_PROVIDER` / `GEMINI_API_KEY` / `LLM_MODEL` | `gemini` / – / `gemini-2.5-flash` | With no key, the agent uses deterministic offline mode |
| `SEARCH_PROVIDER` | `auto` | `auto` = Tavily if `TAVILY_API_KEY` is set, else DuckDuckGo (free); `none` = no web |
| `BATCH_CONCURRENCY` | `4` | Parallel lookups in batch mode |
| `CACHE_TTL_HOURS` | `168` | TTL of cached web / LLM responses |
| `AS_OF_DATE` | today | Reference date for "active" policies and flags (set it for reproducible runs) |
| `LLM_PRICE_*`, `TAVILY_PRICE_PER_QUERY` | Gemini 2.5 Flash / Tavily basic list prices | Cost accounting in the trace |

## 2. Usage

```bash
# one company, pretty output
uv run uw-agent lookup "Volaris"
# raw JSON (the schema below), also saved to a file
uv run uw-agent lookup "Volaris" --json --output out/volaris.json
# homonyms: disambiguate with a state or an explicit ClientId
uv run uw-agent lookup "Transportes Castillo SAPI" --state "Nuevo León"
uv run uw-agent lookup "Productos Lagunera" --client-id YEZG340662Z6Z
# batch: .txt (one name per line) or .csv (name,client_id,state) -> .jsonl or .json
uv run uw-agent batch examples/companies.txt --output out/profiles.jsonl
uv run uw-agent batch examples/companies.csv --output out/profiles.json --concurrency 8
# flags: --no-web, --no-llm, --no-cache
uv run pytest -q                       # 37 offline unit/integration tests
uv run python eval/run_eval.py         # evaluation (see EVALUATION.md)
```

## 3. Architecture

```
                         ┌─────────────────────────── src/agent/orchestrator.py (fixed sequence) ───────────────────────────┐
 "Pemex SA"  ──► 1 RESOLVE ENTITY ──► 2 WATCHLIST (mandatory) ──► 3 SHORT-CIRCUIT? ──► 4 PORTFOLIO+CLAIMS ──► 5 WEB (depth) ──► 6 SYNTHESIS
                 normalize+RapidFuzz    by ClientId + name sweep     active+binding+      SQL aggregates          skipped/light/deep   LLM narrative or
                 legal-form & state     (catches orphan ids,         crítico => skip web  (all numbers)           cached+retried       template fallback
                 LLM tie-break (opt.)    flags homonyms)             summary exposure only
                                                       └──────────► conflict rules ─► confidence formula ─► decision matrix ─► UnderwritingProfile (+ trace)
```

| Layer | Path | Responsibility |
|---|---|---|
| Data | `src/db/loader.py`, `src/db/queries.py` | CSV → DuckDB with explicit types and `dd/mm/yyyy` dates. Precomputed `normalized_name`. An `aliases` table of every (ClientId, raw name) from all three tables. Every aggregate is computed in SQL. |
| Entity resolution | `src/resolution/` | `normalize.py` (accents, casing, punctuation, Mexican legal suffixes, legal-form families, acronym test), `matcher.py` (stage 1, deterministic), `tiebreaker.py` (stage 2, LLM prompt and schema) |
| Tools | `src/tools/` | Tavily and DuckDuckGo behind one interface, `tenacity` retries, SQLite cache for web and LLM responses |
| Agent | `src/agent/` | Orchestrator, rule-based conflict detection, provider-agnostic LLM client (`generate(system, prompt, PydanticModel)`), synthesizer |
| Schema & policy | `src/schemas/` | Pydantic output model, confidence formula, decision matrix |
| CLI | `src/cli.py` | Typer: `lookup`, `batch`, `build-db` |
| Evaluation | `eval/`, `tests/` | Golden set, stress test, reliability/cost report; pytest suite |

### Key design decisions (and why)

1. **Deterministic orchestration, not ReAct.**
   - In compliance work, "did we check the watchlist?" must never depend on what a model happened to choose. The step order is code.
   - The LLM is used in exactly two bounded places: the alias tie-break and the narrative.
   - It cannot change numbers, the confidence score or the action.
2. **The data told us what an "entity" is.**
   - I profiled the data before designing anything. Every `ClientId` has exactly one state and at most one industry, so it behaves like an RFC (one legal entity).
   - **98.9 % of portfolio ClientIds share their normalized name with another ClientId.** "Transportes Castillo" alone is 18 different companies in 9 states.
   - So the agent **never merges two portfolio ClientIds**. A name that maps to several of them is `AMBIGUOUS`, and the profile is not attributed to any of them. Merging them would silently blend other companies' claims and flags into the profile.
   - Disambiguation comes from the legal form typed by the user (`S.C.` ≠ `S.A.P.I.`, while truncations such as `COPPEL SA` ≈ `Coppel S.A. de C.V.` are tolerated), from `--state`, or from `--client-id`.
3. **"Orphan" watchlist ids are the exception.**
   - 7 watchlist rows use ClientIds that do not exist in the portfolio (`FAMS0000xxA1`): PEMEX, Aerovías, TV Azteca, Banco Azteca, Grupo Modelo, Coppel, SuKarne.
   - These are data-entry duplicates, so they are attached to the portfolio entity by name/alias.
   - Each one is also surfaced as a `client_id` conflict, so the master data can be fixed at source.
   - Same-name flags on a **different, existing** ClientId are shown as `homonym_different_client_id`, `binding=false`. They are shown for awareness and never drive a decline.
4. **The watchlist is mandatory and can short-circuit.**
   - It runs for every query, including `NOT_FOUND` and `AMBIGUOUS` ones.
   - An active, binding, `crítico` flag skips web research. Only summary exposure is computed, to quantify what is at stake, and the case is routed to `DECLINE` or `ESCALATE_COMPLIANCE`.
5. **Depth calibration** (`_plan_web`):

| Situation | Web depth |
|---|---|
| Short-circuit | `skipped` |
| Ambiguous entity (results can't be attributed) | `skipped` |
| Resolved; industry present; no flags | `light` (1 query) |
| Industry missing, or any binding flag (especially resolved flags, to check whether news contradicts the resolution), or net-new | `deep` (2–3 queries: profile, adverse news, activity) |

6. **Authority.** The evidence given to the LLM is tagged `[INTERNAL - HIGH AUTHORITY]` / `[WEB - SECONDARY AUTHORITY]`. A web result counts as *relevant* only if it contains every distinctive token of a known alias; "Volaris" news counts for "Controladora Vuela", "Grupo" alone counts for nothing.
7. **Scale.**
   - One shared in-memory alias index; DuckDB cursors per thread.
   - `asyncio.Semaphore` + `to_thread` for the sync SDKs.
   - SQLite cache keyed on a hash of the full request.
   - Exceptions are isolated per company in batch mode, and per step inside a lookup (a failing step is recorded in the trace and the profile degrades instead of crashing).
   - Offline throughput is about **98 lookups/s** on 4 workers. Online, latency is dominated by the web (≈5–10 s per DuckDuckGo query).

## 4. Output schema (`src/schemas/models.py`, version `1.0.0`)

| Field | Meaning |
|---|---|
| `query`, `as_of_date`, `generated_at`, `schema_version` | Request metadata |
| `entity.status` | `RESOLVED` = one legal entity; `AMBIGUOUS` = several equally good legal entities, none attributed; `NOT_FOUND` = net-new |
| `entity.matched_client_ids` / `matched_names` | Every ClientId attributed to the entity (portfolio + orphan watchlist ids) and every raw name variant seen for them |
| `entity.match_score`, `match_method` | 0–100 combined RapidFuzz score; `exact_normalized`, `fuzzy`, `acronym`, `llm_confirmed` or `manual_client_id` |
| `entity.candidates[]` | Every candidate above threshold: ClientId, names, state, policies, premium, score, accepted?, reason (audit trail of the matching) |
| `entity.notes`, `llm_tiebreak_used` | Narrowing steps, merges, LLM reasoning |
| `company_overview` | `summary` (LLM or template), `industry` + `industry_source` (`internal_portfolio` › `web` › `unknown`), `public_company_detected`, `web_red_flags`, `sources` |
| `watchlist` | `checked` (always true unless the step errored), `flags[]` with `match_basis` (`client_id`, `name_alias_orphan_id`, `homonym_different_client_id`) and `binding`; `active_binding_flags`; `highest_active_severity` |
| `portfolio` | Policies total/active, premium and sum insured total/active (MXN), first/last policy dates, `relationship_years`, coverage mix, declared industries, `industry_missing_pct`, locations, policies by year. `null` unless `RESOLVED` |
| `claims` | Counts by status, incurred, reserved, `avg_claim_loss_ratio` (mean of the per-claim column = incurred / policy premium), `portfolio_loss_ratio` = Σ incurred / Σ premium of all the entity's policies, `claim_frequency`, claim types, dates |
| `web` | `depth`, `depth_reason`, `queries`, `findings[]` (title, url, snippet, `relevant`, provider), `error` |
| `conflicts[]` | `field`, `internal_claim`, `external_claim`, `authority_winner` (`internal` / `external` / `unresolved`), `reasoning`, `detected_by` (`rule` / `llm`) |
| `missing_information[]` | `field`, `reason`, `impact` (`low` / `medium` / `high`) |
| `confidence` | `score`, `level`, `components`, `weights`, `penalties`, `formula` (see below) |
| `recommendation` | `action`, `fired_rules[]` (every rule and the action it proposed), `conditions[]`, `narrative` |
| `trace` | `run_id`, per-step `latency_ms`/`status`/`detail`, `short_circuit` (+reason), `web_depth`, cache hits/misses, LLM calls/tokens, web queries, `est_cost_usd`, `llm_mode`, `errors` |

Every section has `sources[]` entries (`source`, `authority`, `reference` = ClientIds, watchlist ids, file or URL), so each statement traces back to a row or a URL.

### Confidence (deterministic, `src/schemas/confidence.py`)

```
score = clip(0.35·entity_match + 0.30·internal_completeness + 0.15·evidence_volume
             + 0.20·external_corroboration − penalties, 0, 1)
```

**Components:**

| Component | How it is computed |
|---|---|
| `entity_match` | `RESOLVED`: score/100. Unconfirmed acronym ≤ 0.6; LLM-confirmed ≥ 0.9. `AMBIGUOUS`: 0.3. `NOT_FOUND`: 0 |
| `internal_completeness` | Mean of four checks: portfolio present · industry declared · tenure = min(years/3, 1) · claims history observable (claims, or ≥ 3 policies; otherwise 0.5) |
| `evidence_volume` | min(log10(1 + policies + claims)/2, 1). 100 records = 1.0 |
| `external_corroboration` | Deliberately skipped (short-circuit or ambiguous): 0.5. Failed or disabled: 0. Otherwise min(relevant findings/3, 1) |

**Penalties:**

| Penalty | Amount |
|---|---|
| Unresolved conflict | 0.05 each (max 0.20) |
| Thin evidence (≤ 2 policies and no relevant web hit) | 0.10 |
| Homonym watchlist flag present | 0.05 |

**Levels:** HIGH ≥ 0.75, MEDIUM ≥ 0.50, LOW < 0.50.

### Recommended actions (`src/schemas/decision.py`)

Severity order: `APPROVE` < `APPROVE_WITH_CONDITIONS` < `REFER_UNDERWRITER` < `ESCALATE_COMPLIANCE` < `DECLINE`. Every rule that fires proposes an action, and the most severe one wins. All fired rules are returned.

| Rule | Condition | Action |
|---|---|---|
| R1 | Active binding `crítico` flag: `sancion_regulatoria` / PEP | ESCALATE_COMPLIANCE (+ short-circuit) |
| R1 | Active binding `crítico` flag: fraud / unpaid premium / credit / litigation | DECLINE (+ short-circuit) |
| R2 | Active `alto` flag: sanction / fraud | ESCALATE_COMPLIANCE |
| R2 | Active `alto` flag: unpaid premium / credit / litigation | REFER_UNDERWRITER |
| R3 | Active PEP flag, any severity (notes require compliance approval) | ESCALATE_COMPLIANCE |
| R4 | Active `medio` / `bajo` flag (non-PEP) | APPROVE_WITH_CONDITIONS |
| R5 | Binding flag marked `resuelto` | APPROVE_WITH_CONDITIONS (obtain resolution evidence) |
| R6 | Portfolio loss ratio > 1.00 | REFER |
| R6 | Portfolio loss ratio > 0.70 | CONDITIONS |
| R6b | > 25 % of ≥ 4 claims disputed | REFER |
| R6b | Any disputed claim | CONDITIONS |
| R7 | Ambiguous entity | REFER (confirm RFC/ClientId) |
| R8 | Net-new company | REFER (full new-business underwriting) |
| R9 | Confidence LOW | at least REFER |
| R10 | Unattributed / homonym active `crítico` or `alto` flag | REFER (verify it is a different entity) |
| R11 | LLM-reported web red flag | REFER |
| R12 | 1 unresolved conflict | CONDITIONS |
| R12 | ≥ 2 unresolved conflicts | REFER |
| R0 | No rule fired | APPROVE |

### Conflict rules (`src/agent/conflicts.py`)

**Watchlist.** These rules fire on flags attributed to the entity:
- the resolved date is in the future
- the flag is "resuelto" but its notes describe an ongoing matter
- the notes mention a year later than the resolution date (e.g. Volaris: resolved 2022, note says 2023; Coppel: resolved 2021, note says 2022)
- the resolution date is earlier than the flag date
- the flag is "activo" but its notes say it is closed
- the watchlist ClientId is different from the portfolio ClientId

**Industry:**
- the entity's policies declare more than one industry
- the trade name implies a sector the declared industry contradicts (Tecnologías Bajío → *Construcción*)
- ≥ 40 % of the policies are `Agrícola` coverage while the industry is not agricultural
- web industry ≠ internal industry (needs the LLM)

**Web vs. watchlist:** a resolved flag together with relevant adverse news of the same kind.

When internal data wins, the conflict is still shown. A conflict that cannot be settled automatically is marked `unresolved` and lowers confidence.

## 5. Evaluation (summary — full report in [EVALUATION.md](EVALUATION.md))

| Metric (offline, golden set of 25 hand-verified cases) | Value |
|---|---|
| Entity status / ClientId-set accuracy | 1.00 / 1.00 |
| Recommended-action accuracy · under-escalations | 1.00 · 0 |
| Short-circuit accuracy · watchlist-flag precision / recall | 1.00 · 1.00 / 1.00 |
| Expected-conflict recall | 1.00 |
| Determinism (two identical runs) | 25 / 25 |
| Stress test, 500 perturbed real names: false-resolution rate | **0.0 %** |
| Same, with the client's state as hint: exact resolution | 67 % (the rest are still-ambiguous, never wrong) |
| Projected online cost (Gemini 2.5 Flash + Tavily) | ≈ US$0.007 per lookup (≈ US$7 per 1,000); $0 offline / DuckDuckGo without LLM |

## 6. Write-up: tradeoffs, limitations, next steps

**Tradeoffs I chose deliberately**

- **Precision over recall in entity resolution.** A wrong merge contaminates a profile with another company's claims and flags, and the underwriter cannot see it. An `AMBIGUOUS` answer is visible and cheap to fix (`--state`, `--client-id`). As a result, most random names come back `AMBIGUOUS` without hints, because that is the truth of this dataset.
- **Rules over model judgment for the decision.** The matrix is auditable and testable, and its thresholds are policy choices that a real underwriting team would own. The LLM adds language, not authority.
- **Compliance-conservative attribution.** A watchlist flag on a watchlist-only id is attributed to the same-name portfolio entity (risk of a false positive, which a reviewer can clear) rather than dropped (risk of a missed sanction).
- **Cheap web relevance (token containment)** instead of an LLM relevance judgment on every snippet. It is deterministic and free, but it misses paraphrases.

**Known limitations**

- The golden set (25 cases) was written by me from the data. Its *expected actions* encode my decision matrix, so it measures correct implementation and attribution, not business-optimal decisions. It should be re-labelled by underwriters.
- Offline, the web-vs-internal checks are keyword-based. Industry inference from the web and red-flag extraction need the LLM. Without a key, `company_overview.industry` stays `unknown` when the portfolio has none.
- DuckDuckGo is free but rate-limited and slow (≈5–10 s/query). Batch runs online should use Tavily and a warm cache.
- With a state hint, typos and dropped legal forms still leave about half of the lookups ambiguous (residual homonyms in the same state with different legal forms). The fuzzy margin (4 pts) groups similar names, and a smarter ranker would narrow further.
- Acronym detection is syllabic/initialism only. Opaque tickers ("KOF") work only because they exist as aliases in the data.
- The LLM path (Gemini) is implemented, cached and validated against Pydantic, but the numbers in EVALUATION.md come from offline and DuckDuckGo runs, because no API key was available in the build environment. Its token cost is *projected* from prompt sizes.
- "Active" for policies and flags is relative to `AS_OF_DATE`. Several watchlist resolutions are dated after the build date, and they are surfaced as conflicts.

**With more time**

1. A learned or LLM re-ranker over the candidate list, using address, coverage mix and industry to separate homonyms; an RFC field in the input contract.
2. Real-world data feeds: SAT 69-B (EFOS) and OFAC/UN sanction lists as structured, mandatory checks before free-text web search.
3. News date extraction, so "resolved flag vs. recent news" compares dates instead of keywords.
4. Persisted traces (OpenTelemetry/JSONL) with dashboards for cost, latency, cache-hit rate and action drift; regression gating of the golden set in CI.
5. Underwriter feedback loop: capture overrides of the recommended action as new labelled cases.
