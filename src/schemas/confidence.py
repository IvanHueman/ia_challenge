"""Deterministic confidence score. The LLM never produces this number.

    score = clip( 0.35*entity_match
                + 0.30*internal_completeness
                + 0.15*evidence_volume
                + 0.20*external_corroboration
                - penalties, 0, 1)

Components (each in [0, 1]):
  entity_match            RESOLVED: match_score/100 (acronym w/o LLM confirmation: 0.6,
                          LLM-confirmed: >= 0.9); AMBIGUOUS: 0.3; NOT_FOUND: 0.0
  internal_completeness   mean of [portfolio present, industry declared,
                          tenure = min(years/3, 1), claims history observable]
                          (0 when the entity is not resolved internally)
  evidence_volume         min(log10(1 + policies + claims) / 2, 1)  -> 100 records = 1.0
  external_corroboration  web deliberately skipped (short-circuit / ambiguous): 0.5 (neutral,
                          decision rests on internal data by design); web failed/disabled: 0.0;
                          otherwise min(relevant_findings / 3, 1)
Penalties:
  unresolved_conflicts    0.05 per conflict whose authority_winner == "unresolved" (max 0.20)
  thin_evidence           0.10 if <= 2 policies and no relevant web finding
  homonym_flags           0.05 if a same-name/different-ClientId watchlist flag exists
Levels: HIGH >= 0.75, MEDIUM >= 0.50, LOW < 0.50
"""
from __future__ import annotations

import math

from src.schemas.models import (
    ClaimsSection, ConfidenceBreakdown, Conflict, EntityResolution, EntityStatus,
    PortfolioSection, WatchlistSection, WebSection,
)

WEIGHTS = {"entity_match": 0.35, "internal_completeness": 0.30, "evidence_volume": 0.15, "external_corroboration": 0.20}
FORMULA = ("clip(0.35*entity_match + 0.30*internal_completeness + 0.15*evidence_volume "
           "+ 0.20*external_corroboration - penalties, 0, 1)")


def compute_confidence(
    entity: EntityResolution,
    portfolio: PortfolioSection | None,
    claims: ClaimsSection | None,
    watchlist: WatchlistSection,
    web: WebSection,
    conflicts: list[Conflict],
) -> ConfidenceBreakdown:
    # --- entity match
    if entity.status == EntityStatus.RESOLVED:
        em = entity.match_score / 100
        if entity.match_method == "acronym" and not entity.llm_tiebreak_used:
            em = min(em, 0.6)
        if entity.match_method == "llm_confirmed":
            em = max(em, 0.9)
    elif entity.status == EntityStatus.AMBIGUOUS:
        em = 0.3
    else:
        em = 0.0

    # --- internal completeness
    if entity.status == EntityStatus.RESOLVED:
        parts = [
            1.0 if portfolio and portfolio.total_policies > 0 else 0.0,
            1.0 if portfolio and portfolio.declared_industries else 0.0,
            min((portfolio.relationship_years if portfolio else 0) / 3, 1.0),
            (1.0 if claims and claims.claim_count > 0 else
             (1.0 if portfolio and portfolio.total_policies >= 3 else 0.5)) if portfolio else 0.0,
        ]
        ic = sum(parts) / len(parts)
    else:
        ic = 0.0

    # --- evidence volume
    n = (portfolio.total_policies if portfolio else 0) + (claims.claim_count if claims else 0)
    ev = min(math.log10(1 + n) / 2, 1.0)

    # --- external corroboration
    relevant = sum(1 for f in web.findings if f.relevant)
    if web.depth == "skipped":
        ec = 0.0 if web.error else 0.5   # disabled by config != deliberately skipped
    elif web.error and not web.findings:
        ec = 0.0
    else:
        ec = min(relevant / 3, 1.0)

    components = {"entity_match": round(em, 3), "internal_completeness": round(ic, 3),
                  "evidence_volume": round(ev, 3), "external_corroboration": round(ec, 3)}
    penalties = {}
    unresolved = sum(1 for c in conflicts if c.authority_winner == "unresolved")
    if unresolved:
        penalties["unresolved_conflicts"] = round(min(0.05 * unresolved, 0.20), 3)
    if (portfolio.total_policies if portfolio else 0) <= 2 and relevant == 0:
        penalties["thin_evidence"] = 0.10
    if any(f.match_basis == "homonym_different_client_id" for f in watchlist.flags):
        penalties["homonym_flags"] = 0.05

    raw = sum(WEIGHTS[k] * v for k, v in components.items()) - sum(penalties.values())
    score = round(max(0.0, min(1.0, raw)), 3)
    level = "HIGH" if score >= 0.75 else "MEDIUM" if score >= 0.5 else "LOW"
    return ConfidenceBreakdown(score=score, level=level, components=components, weights=WEIGHTS,
                               penalties=penalties, formula=FORMULA)
