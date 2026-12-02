# Evaluation run (web=on:duckduckgo, llm=off)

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
| mean_confidence_correct | 0.678 |
| mean_confidence_incorrect | None |
| latency_ms_p50 | 13183.1 |
| latency_ms_p95 | 23922.0 |
| web_depth_distribution | {'skipped': 7, 'deep': 15, 'light': 3} |
| cost_usd_total | 0.0 |

Determinism: 17/25 identical across two runs

| id | query | status | action (got / expected) | conf | SC | web | ok |
|---|---|---|---|---|---|---|---|
| G01 | PEMEX | RESOLVED | ESCALATE_COMPLIANCE / ESCALATE_COMPLIANCE | 0.733 | True | skipped | ✅ |
| G02 | petroleos mexicanos sa de cv | RESOLVED | ESCALATE_COMPLIANCE / ESCALATE_COMPLIANCE | 0.733 | True | skipped | ✅ |
| G03 | Volaris | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.852 | False | deep | ✅ |
| G04 | AEROVIAS DE MEXICO | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.762 | False | deep | ✅ |
| G05 | Grupo Elektra | RESOLVED | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.891 | False | deep | ✅ |
| G06 | TV Azteca | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.908 | False | deep | ✅ |
| G07 | Banco Azteca | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.691 | False | deep | ✅ |
| G08 | Grupo Modelo | RESOLVED | ESCALATE_COMPLIANCE / ESCALATE_COMPLIANCE | 0.882 | False | deep | ✅ |
| G09 | Coppel | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.84 | False | deep | ✅ |
| G10 | Deacero | RESOLVED | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.838 | False | deep | ✅ |
| G11 | SuKarne | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.627 | False | deep | ✅ |
| G12 | Jabali SA de CV | RESOLVED | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.638 | False | deep | ✅ |
| G13 | Transportes Castillo SAPI | RESOLVED | DECLINE / DECLINE | 0.828 | True | skipped | ✅ |
| G14 | Distribuidora Omega S.A. | AMBIGUOUS | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.105 | False | skipped | ✅ |
| G15 | Tecnologías Bajío | AMBIGUOUS | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.105 | False | skipped | ✅ |
| G16 | Tecnologias Bajio SACV | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.8 | False | light | ✅ |
| G17 | Acme Widgets SA de CV | NOT_FOUND | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.133 | False | deep | ✅ |
| G18 | Grupo Bimbo | RESOLVED | APPROVE / APPROVE | 0.838 | False | deep | ✅ |
| G19 | Deaccero | RESOLVED | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.815 | False | deep | ✅ |
| G20 | Coca-Cola FEMSA | RESOLVED | APPROVE / APPROVE | 0.713 | False | light | ✅ |
| G21 | KOF | RESOLVED | APPROVE / APPROVE | 0.913 | False | light | ✅ |
| G22 | Alpek | RESOLVED | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.913 | False | deep | ✅ |
| G23 | Servicios Hidalgo S.A.P.I. de C.V. | RESOLVED | ESCALATE_COMPLIANCE / ESCALATE_COMPLIANCE | 0.62 | True | skipped | ✅ |
| G24 | BITAL | RESOLVED | APPROVE_WITH_CONDITIONS / APPROVE_WITH_CONDITIONS | 0.718 | False | deep | ✅ |
| G25 | Azteca | AMBIGUOUS | REFER_UNDERWRITER / REFER_UNDERWRITER | 0.055 | False | skipped | ✅ |

## Entity-resolution stress test

n=100 seed=7 outcomes={'ambiguous_contains_truth': 95, 'resolved_correct': 5}

- truth recall (true id among accepted): **1.0**
- correct (resolved to truth, or ambiguous only when the name is genuinely shared): **1.0**
- false resolution (confidently wrong id): **0.0**

| perturbation | n | correct | wrong/missed |
|---|---|---|---|
| drop_suffix | 18 | 1.0 | 0 |
| identity | 21 | 1.0 | 0 |
| lower_no_punct | 17 | 1.0 | 0 |
| no_accents | 7 | 1.0 | 0 |
| suffix_format | 17 | 1.0 | 0 |
| typo | 8 | 1.0 | 0 |
| upper | 12 | 1.0 | 0 |

Homonym prevalence: 8469/8565 (98.9%) portfolio ClientIds share a normalized name.

With the client's state as hint: exact=0.7 false=0.0 missed=0.0 outcomes={'ambiguous_contains_truth': 30, 'resolved_correct': 70}

| perturbation | n | exact | wrong | missed |
|---|---|---|---|---|
| drop_suffix | 18 | 0.5 | 0 | 0 |
| identity | 21 | 0.762 | 0 | 0 |
| lower_no_punct | 17 | 0.824 | 0 | 0 |
| no_accents | 7 | 0.857 | 0 | 0 |
| suffix_format | 17 | 0.647 | 0 | 0 |
| typo | 8 | 0.5 | 0 | 0 |
| upper | 12 | 0.833 | 0 | 0 |

## Batch / reliability

```json
{
  "n": 30,
  "concurrency": 4,
  "seconds": 17.53,
  "lookups_per_second": 1.7,
  "errors": 0,
  "status_distribution": {
    "AMBIGUOUS": 25,
    "RESOLVED": 5
  },
  "action_distribution": {
    "REFER_UNDERWRITER": 25,
    "APPROVE": 5
  },
  "short_circuits": 0,
  "stage_latency_ms_p50": {
    "1_resolve_entity": 13.1,
    "2_watchlist_check": 4.7,
    "4_portfolio_claims": 0.0,
    "5_web_research": 0.1,
    "6_synthesis": 0.0
  },
  "stage_latency_ms_p95": {
    "1_resolve_entity": 30.5,
    "2_watchlist_check": 16.3,
    "4_portfolio_claims": 44.1,
    "5_web_research": 10274.3,
    "6_synthesis": 0.0
  }
}
```

## Cost

```json
{
  "measured_avg_usd_per_lookup": 0.0,
  "projected_online": {
    "avg_tokens_in": 1395,
    "avg_tokens_out": 526,
    "avg_web_queries": 0.65,
    "avg_llm_usd": 0.00173,
    "avg_tavily_usd": 0.00524,
    "avg_total_usd_tavily": 0.00697,
    "avg_total_usd_duckduckgo": 0.00173,
    "per_1000_lookups_tavily_usd": 6.97,
    "note": "Cache hits cost $0; the short-circuit and ambiguity rules remove web cost for those lookups."
  }
}
```