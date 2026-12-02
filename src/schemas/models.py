"""Output schema of the underwriting intelligence profile (Pydantic v2).

Design rules encoded here:
* Every number comes from SQL over internal data (never from the LLM).
* Every section carries the sources it was built from (`SourceRef`).
* Conflicts and missing information are first-class lists, not prose.
* `confidence` and `recommendation` are computed deterministically in Python
  (see `confidence.py` and `decision.py`); the LLM only writes narrative.
"""
from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

SCHEMA_VERSION = "1.0.0"


class Authority(str, Enum):
    INTERNAL = "INTERNAL - HIGH AUTHORITY"
    WEB = "WEB - SECONDARY AUTHORITY"
    DERIVED = "DERIVED - COMPUTED"
    LLM = "LLM - INFERENCE"


class SourceRef(BaseModel):
    source: Literal["portfolio", "claims", "watchlist", "web", "llm", "computed"]
    authority: Authority
    reference: str = Field(description="Row ids, ClientIds, URL or rule name that backs the statement")


class RecommendedAction(str, Enum):
    APPROVE = "APPROVE"
    APPROVE_WITH_CONDITIONS = "APPROVE_WITH_CONDITIONS"
    REFER_UNDERWRITER = "REFER_UNDERWRITER"
    ESCALATE_COMPLIANCE = "ESCALATE_COMPLIANCE"
    DECLINE = "DECLINE"


# Ordered by severity; the decision matrix takes the max across all fired rules.
ACTION_SEVERITY = {
    RecommendedAction.APPROVE: 0,
    RecommendedAction.APPROVE_WITH_CONDITIONS: 1,
    RecommendedAction.REFER_UNDERWRITER: 2,
    RecommendedAction.ESCALATE_COMPLIANCE: 3,
    RecommendedAction.DECLINE: 4,
}


class EntityStatus(str, Enum):
    RESOLVED = "RESOLVED"            # one legal entity (one or more ClientIds known to be the same)
    AMBIGUOUS = "AMBIGUOUS"          # several distinct legal entities match equally well
    NOT_FOUND = "NOT_FOUND"          # nothing internal above threshold -> net-new prospect


class Candidate(BaseModel):
    client_id: str
    names: list[str]
    best_score: float
    state: str | None = None
    policies: int = 0
    premium_mxn: float = 0.0
    accepted: bool
    reason: str


class EntityResolution(BaseModel):
    query: str
    normalized_query: str
    status: EntityStatus
    resolved_name: str | None = Field(None, description="Most frequent raw name across matched ClientIds")
    matched_client_ids: list[str] = []
    matched_names: list[str] = Field([], description="Every raw name variant attached to the matched ClientIds")
    match_score: float = Field(0.0, description="0-100; best combined RapidFuzz score (or 100 for exact normalized)")
    match_method: str = Field("", description="exact_normalized | fuzzy | acronym | llm_confirmed | manual_client_id")
    candidates: list[Candidate] = []
    llm_tiebreak_used: bool = False
    notes: list[str] = []


class WatchlistFlag(BaseModel):
    watchlist_id: str
    client_id: str
    client_name: str
    flag_type: str
    severity: Literal["crítico", "alto", "medio", "bajo"]
    status: Literal["activo", "resuelto"]
    flag_date: date
    resolved_date: date | None = None
    notes: str
    match_basis: Literal["client_id", "name_alias_orphan_id", "homonym_different_client_id"] = Field(
        description="client_id: exact id join. name_alias_orphan_id: watchlist ClientId does not exist in "
        "the portfolio, matched by name alias (e.g. PEMEX). homonym_different_client_id: same normalized "
        "name but a different, existing ClientId -> likely a different legal entity, shown for awareness only."
    )
    binding: bool = Field(description="True if the flag is attributed to this entity and drives the decision")


class WatchlistSection(BaseModel):
    checked: bool = True
    flags: list[WatchlistFlag] = []
    active_binding_flags: int = 0
    highest_active_severity: str | None = None
    sources: list[SourceRef] = []


class PortfolioSection(BaseModel):
    total_policies: int
    active_policies: int
    total_premium_mxn: float
    active_premium_mxn: float
    total_sum_insured_mxn: float
    active_sum_insured_mxn: float
    first_policy_start: date | None
    last_policy_end: date | None
    relationship_years: float
    coverage_types: dict[str, int]
    declared_industries: dict[str, int]
    industry_missing_pct: float
    locations: list[str]
    policies_by_year: dict[str, int]
    sources: list[SourceRef] = []


class ClaimsSection(BaseModel):
    claim_count: int
    open_claims: int
    disputed_claims: int
    closed_claims: int
    total_incurred_mxn: float
    total_reserved_mxn: float
    avg_claim_loss_ratio: float | None = Field(description="Mean of the per-claim loss_ratio column (incurred / policy premium)")
    max_claim_loss_ratio: float | None
    portfolio_loss_ratio: float | None = Field(description="sum(incurred) / sum(premium) over ALL policies of the entity")
    claim_frequency: float | None = Field(description="claims per policy")
    first_claim_date: date | None
    last_claim_date: date | None
    claim_types: dict[str, int]
    sources: list[SourceRef] = []


class WebFinding(BaseModel):
    query: str
    title: str
    url: str
    snippet: str
    relevant: bool = Field(description="Snippet/title mentions the entity name (deterministic token check)")
    provider: str


class WebSection(BaseModel):
    depth: Literal["skipped", "light", "deep"]
    depth_reason: str
    queries: list[str] = []
    findings: list[WebFinding] = []
    provider: str | None = None
    error: str | None = None


class Conflict(BaseModel):
    field: str
    internal_claim: str
    external_claim: str = Field(description="The contradicting claim (web, or another internal record)")
    authority_winner: Literal["internal", "external", "unresolved"]
    reasoning: str
    detected_by: Literal["rule", "llm"]


class MissingInfo(BaseModel):
    field: str
    reason: str
    impact: Literal["low", "medium", "high"] = "medium"


class CompanyOverview(BaseModel):
    summary: str
    industry: str | None
    industry_source: str = Field(description="internal_portfolio | web | unknown")
    public_company_detected: bool | None = None
    web_red_flags: list[str] = []
    sources: list[SourceRef] = []


class ConfidenceBreakdown(BaseModel):
    score: float = Field(ge=0.0, le=1.0)
    level: Literal["HIGH", "MEDIUM", "LOW"]
    components: dict[str, float]
    weights: dict[str, float]
    penalties: dict[str, float]
    formula: str


class Recommendation(BaseModel):
    action: RecommendedAction
    fired_rules: list[str] = Field(description="Every decision rule that fired, with its proposed action")
    conditions: list[str] = []
    narrative: str = ""


class StepTrace(BaseModel):
    step: str
    status: Literal["ok", "skipped", "error", "short_circuit"]
    latency_ms: float
    detail: str = ""


class ExecutionTrace(BaseModel):
    run_id: str
    started_at: datetime
    total_latency_ms: float = 0.0
    steps: list[StepTrace] = []
    short_circuit: bool = False
    short_circuit_reason: str | None = None
    web_depth: str = "skipped"
    cache_hits: int = 0
    cache_misses: int = 0
    llm_calls: int = 0
    llm_tokens_in: int = 0
    llm_tokens_out: int = 0
    web_queries: int = 0
    est_cost_usd: float = 0.0
    llm_mode: str = "offline"
    errors: list[str] = []


class UnderwritingProfile(BaseModel):
    schema_version: str = SCHEMA_VERSION
    query: str
    as_of_date: date
    generated_at: datetime
    entity: EntityResolution
    company_overview: CompanyOverview
    watchlist: WatchlistSection
    portfolio: PortfolioSection | None = None
    claims: ClaimsSection | None = None
    web: WebSection
    conflicts: list[Conflict] = []
    missing_information: list[MissingInfo] = []
    confidence: ConfidenceBreakdown
    recommendation: Recommendation
    trace: ExecutionTrace
