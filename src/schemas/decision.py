"""Deterministic decision matrix -> RecommendedAction.

Every rule that fires proposes an action; the final action is the MOST SEVERE
proposal (APPROVE < APPROVE_WITH_CONDITIONS < REFER_UNDERWRITER <
ESCALATE_COMPLIANCE < DECLINE). All fired rules are returned so the
underwriter sees *why*, not just *what*.

Watchlist rules only consider *binding* flags (attributed to this entity).
"""
from __future__ import annotations

from src.schemas.models import (
    ACTION_SEVERITY, ClaimsSection, ConfidenceBreakdown, Conflict, EntityResolution, EntityStatus,
    RecommendedAction as A, WatchlistFlag, WatchlistSection,
)

COMPLIANCE_FLAGS = {"sancion_regulatoria", "persona_politicamente_expuesta", "investigacion_fraude"}
# Thresholds (documented in README)
LR_REFER = 1.00      # portfolio loss ratio above which the account is unprofitable
LR_CONDITIONS = 0.70
DISPUTE_SHARE_REFER = 0.25


def is_short_circuit_flag(f: WatchlistFlag) -> bool:
    """Active, binding, critical-severity flag => stop deep research."""
    return f.binding and f.status == "activo" and f.severity == "crítico"


def critical_action(f: WatchlistFlag) -> A:
    # Sanctions / PEP are regulatory matters that compliance must own;
    # fraud, unpaid premiums, credit or litigation at critical severity are declinable.
    return A.ESCALATE_COMPLIANCE if f.flag_type in {"sancion_regulatoria", "persona_politicamente_expuesta"} else A.DECLINE


def decide(
    entity: EntityResolution,
    watchlist: WatchlistSection,
    claims: ClaimsSection | None,
    conflicts: list[Conflict],
    confidence: ConfidenceBreakdown,
    web_red_flags: list[str],
) -> tuple[A, list[str], list[str]]:
    fired: list[tuple[A, str]] = []
    conditions: list[str] = []

    if entity.status == EntityStatus.NOT_FOUND:
        fired.append((A.REFER_UNDERWRITER, "R8 net-new: no internal record; full new-business underwriting required"))
        conditions.append("Collect RFC, financial statements and loss runs from prior insurer")
    if entity.status == EntityStatus.AMBIGUOUS:
        fired.append((A.REFER_UNDERWRITER, f"R7 ambiguous entity: {sum(c.accepted for c in entity.candidates)} candidate legal entities share the name"))
        conditions.append("Confirm ClientId/RFC or state and re-run with --client-id / --state")

    for f in watchlist.flags:
        if not f.binding:
            if f.status == "activo" and f.severity in {"crítico", "alto"}:
                fired.append((A.REFER_UNDERWRITER, f"R10 unattributed flag {f.watchlist_id} ({f.flag_type}/{f.severity}) "
                                                   f"on ClientId {f.client_id}: verify it is a different entity"))
            continue
        tag = f"{f.watchlist_id} {f.flag_type}/{f.severity}/{f.status}"
        if f.status == "activo":
            if f.severity == "crítico":
                fired.append((critical_action(f), f"R1 active critical flag {tag}"))
            elif f.flag_type == "persona_politicamente_expuesta":
                fired.append((A.ESCALATE_COMPLIANCE, f"R3 active PEP flag {tag}: compliance approval required"))
            elif f.severity == "alto":
                act = A.ESCALATE_COMPLIANCE if f.flag_type in COMPLIANCE_FLAGS else A.REFER_UNDERWRITER
                fired.append((act, f"R2 active high flag {tag}"))
            else:
                fired.append((A.APPROVE_WITH_CONDITIONS, f"R4 active {f.severity} flag {tag}"))
                conditions.append(f"Monitor {f.flag_type} ({f.watchlist_id}) at renewal")
        else:
            fired.append((A.APPROVE_WITH_CONDITIONS, f"R5 resolved flag {tag}: confirm resolution evidence"))
            conditions.append(f"Obtain documentary evidence that {f.watchlist_id} was resolved")

    if claims and claims.claim_count:
        lr = claims.portfolio_loss_ratio or 0.0
        if lr > LR_REFER:
            fired.append((A.REFER_UNDERWRITER, f"R6 portfolio loss ratio {lr:.2f} > {LR_REFER}"))
        elif lr > LR_CONDITIONS:
            fired.append((A.APPROVE_WITH_CONDITIONS, f"R6 portfolio loss ratio {lr:.2f} > {LR_CONDITIONS}"))
            conditions.append("Re-rate or raise deductibles given elevated loss ratio")
        share = claims.disputed_claims / claims.claim_count
        if claims.claim_count >= 4 and share > DISPUTE_SHARE_REFER:
            fired.append((A.REFER_UNDERWRITER, f"R6b {share:.0%} of claims in dispute"))
        elif claims.disputed_claims:
            fired.append((A.APPROVE_WITH_CONDITIONS, f"R6b {claims.disputed_claims} claim(s) in dispute"))
            conditions.append("Review disputed claims before binding")

    unresolved = [c for c in conflicts if c.authority_winner == "unresolved"]
    if unresolved:
        fired.append((A.REFER_UNDERWRITER if len(unresolved) >= 2 else A.APPROVE_WITH_CONDITIONS,
                      f"R12 {len(unresolved)} unresolved source conflict(s)"))
    for rf in web_red_flags:
        fired.append((A.REFER_UNDERWRITER, f"R11 web red flag: {rf}"))
    if confidence.level == "LOW":
        fired.append((A.REFER_UNDERWRITER, f"R9 low confidence ({confidence.score})"))

    if not fired:
        fired.append((A.APPROVE, "R0 no adverse findings"))
    action = max((a for a, _ in fired), key=lambda a: ACTION_SEVERITY[a])
    rules = [f"{a.value}: {r}" for a, r in sorted(fired, key=lambda x: -ACTION_SEVERITY[x[0]])]
    return action, rules, list(dict.fromkeys(conditions))
