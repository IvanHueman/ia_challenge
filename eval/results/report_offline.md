# Evaluation run (web=off, llm=off)

## Golden set

| metric | value |
|---|---|
| cases | 25 |
| errors | 0 |
| entity_status_accuracy | 1.0 |
| entity_id_accuracy | 1.0 |
| action_accuracy | 1.0 |
| under_escalations | 0 |
| short_circuit_accuracy | 1.0 |
| watchlist_flag_precision | 1.0 |
| watchlist_flag_recall | 1.0 |
| expected_conflict_recall | 1.0 |
| mean_confidence_correct | 0.585 |
| mean_confidence_incorrect | None |
| latency_ms_p50 | 27.9 |
| latency_ms_p95 | 40.4 |
| web_depth_distribution | {'skipped': 25} |
| cost_usd_total | 0.0 |

Determinism: 25/25 identical across two runs

| id | query | status | action (got / expected) | conf | SC | web | ok |
|---|---|---|---|---|---|---|---|
| G01 | PEMEX | RESOLVED | ESCALATE_COMPLIANCE / ESCALATE_COMPLIANCE | 0.733 | True | skipped | ✅ |
| G02 | petroleos mexicanos sa de cv | RESOLVED | ESCALATE_COMPLIANCE / ESCALATE_COMPLIANCE | 0.733 | True | skipped | ✅ |
| G03 | Volaris | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.652 | False | skipped | ✅ |
| G04 | AEROVIAS DE MEXICO | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.562 | False | skipped | ✅ |
| G05 | Grupo Elektra | RESOLVED | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.691 | False | skipped | ✅ |
| G06 | TV Azteca | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.708 | False | skipped | ✅ |
| G07 | Banco Azteca | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.691 | False | skipped | ✅ |
| G08 | Grupo Modelo | RESOLVED | ESCALATE_COMPLIANCE / ESCALATE_COMPLIANCE | 0.682 | False | skipped | ✅ |
| G09 | Coppel | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.64 | False | skipped | ✅ |
| G10 | Deacero | RESOLVED | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.638 | False | skipped | ✅ |
| G11 | SuKarne | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.627 | False | skipped | ✅ |
| G12 | Jabali SA de CV | RESOLVED | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.638 | False | skipped | ✅ |
| G13 | Transportes Castillo SAPI | RESOLVED | DECLINE / DECLINE | 0.828 | True | skipped | ✅ |
| G14 | Distribuidora Omega S.A. | AMBIGUOUS | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.105 | False | skipped | ✅ |
| G15 | Tecnologías Bajío | AMBIGUOUS | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.105 | False | skipped | ✅ |
| G16 | Tecnologias Bajio SACV | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.8 | False | skipped | ✅ |
| G17 | Acme Widgets SA de CV | NOT_FOUND | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.0 | False | skipped | ✅ |
| G18 | Grupo Bimbo | RESOLVED | APPROVE / APPROVE | 0.638 | False | skipped | ✅ |
| G19 | Deaccero | RESOLVED | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.615 | False | skipped | ✅ |
| G20 | Coca-Cola FEMSA | RESOLVED | APPROVE / APPROVE | 0.713 | False | skipped | ✅ |
| G21 | KOF | RESOLVED | APPROVE / APPROVE | 0.713 | False | skipped | ✅ |
| G22 | Alpek | RESOLVED | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.713 | False | skipped | ✅ |
| G23 | Servicios Hidalgo S.A.P.I. de C.V. | RESOLVED | ESCALATE_COMPLIANCE / ESCALATE_COMPLIANCE | 0.62 | True | skipped | ✅ |
| G24 | BITAL | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.718 | False | skipped | ✅ |
| G25 | Azteca | AMBIGUOUS | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.055 | False | skipped | ✅ |

## Entity-resolution stress test

n=500 seed=7 outcomes={'ambiguous_contains_truth': 479, 'resolved_correct': 21}

- truth recall (true id among accepted): **1.0**
- correct (resolved to truth, or ambiguous only when the name is genuinely shared): **1.0**
- false resolution (confidently wrong id): **0.0**

| perturbation | n | correct | wrong/missed |
|---|---|---|---|
| drop_suffix | 54 | 1.0 | 0 |
| identity | 110 | 1.0 | 0 |
| lower_no_punct | 54 | 1.0 | 0 |
| no_accents | 64 | 1.0 | 0 |
| suffix_format | 63 | 1.0 | 0 |
| typo | 72 | 1.0 | 0 |
| upper | 83 | 1.0 | 0 |

Homonym prevalence: 8469/8565 (98.9%) portfolio ClientIds share a normalized name.

With the client's state as hint: exact=0.672 false=0.0 missed=0.0 outcomes={'resolved_correct': 336, 'ambiguous_contains_truth': 164}

| perturbation | n | exact | wrong | missed |
|---|---|---|---|---|
| drop_suffix | 54 | 0.426 | 0 | 0 |
| identity | 110 | 0.736 | 0 | 0 |
| lower_no_punct | 54 | 0.667 | 0 | 0 |
| no_accents | 64 | 0.75 | 0 | 0 |
| suffix_format | 63 | 0.746 | 0 | 0 |
| typo | 72 | 0.472 | 0 | 0 |
| upper | 83 | 0.807 | 0 | 0 |

## Batch / reliability

```json
{
  "n": 200,
  "concurrency": 4,
  "seconds": 2.04,
  "lookups_per_second": 98.0,
  "errors": 0,
  "status_distribution": {
    "AMBIGUOUS": 176,
    "RESOLVED": 24
  },
  "action_distribution": {
    "REFER_UNDERWRITER": 182,
    "APPROVE": 17,
    "APPROVE_WITH_CONDITIONS": 1
  },
  "short_circuits": 0,
  "stage_latency_ms_p50": {
    "1_resolve_entity": 19.8,
    "2_watchlist_check": 12.1,
    "4_portfolio_claims": 0.0,
    "5_web_research": 0.1,
    "6_synthesis": 0.0
  },
  "stage_latency_ms_p95": {
    "1_resolve_entity": 29.3,
    "2_watchlist_check": 24.5,
    "4_portfolio_claims": 47.2,
    "5_web_research": 0.2,
    "6_synthesis": 0.0
  }
}
```

## Cost

```json
{
  "measured_avg_usd_per_lookup": 0.0,
  "projected_online": {
    "avg_tokens_in": 973,
    "avg_tokens_out": 569,
    "avg_web_queries": 0.32,
    "avg_llm_usd": 0.00172,
    "avg_tavily_usd": 0.00256,
    "avg_total_usd_tavily": 0.00428,
    "avg_total_usd_duckduckgo": 0.00172,
    "per_1000_lookups_tavily_usd": 4.28,
    "note": "Cache hits cost $0; the short-circuit and ambiguity rules remove web cost for those lookups."
  }
}
```