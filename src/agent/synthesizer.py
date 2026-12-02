"""Step 6: audited synthesis.

The LLM receives evidence lines tagged by authority and returns a constrained
Pydantic object containing ONLY narrative/qualitative fields. Numbers,
confidence and the recommended action are computed elsewhere and are not
editable by the model. If the LLM is unavailable or returns invalid output,
a deterministic template produces the same fields (``llm_mode=offline``).
"""
from __future__ import annotations

from pydantic import BaseModel, Field

from src.agent.llm import LLMUsage
from src.schemas.models import (
    ClaimsSection, EntityResolution, PortfolioSection, WatchlistSection, WebSection,
)

SYSTEM = (
    "You are an underwriting analyst assistant for a P&C insurer in Mexico. You write a concise, factual "
    "profile from the evidence provided. Rules: (1) [INTERNAL - HIGH AUTHORITY] evidence outranks "
    "[WEB - SECONDARY AUTHORITY]. (2) Never invent numbers, dates or facts not in the evidence. "
    "(3) If web results do not clearly refer to this company, say so. (4) Report every disagreement "
    "between web and internal evidence in web_conflicts instead of choosing silently. "
    "(5) web_red_flags only for adverse facts explicitly stated in web snippets about THIS company, citing the URL. "
    "Write in English."
)


class LLMConflict(BaseModel):
    field: str
    internal_claim: str
    external_claim: str
    reasoning: str


class SynthesisOutput(BaseModel):
    company_summary: str = Field(description="2-4 sentences: who the company is and the relationship with us")
    web_industry: str | None = Field(None, description="Industry suggested by web evidence, or null")
    public_company: bool | None = Field(None, description="True if web evidence shows a listed/well-known company")
    web_red_flags: list[str] = Field(default_factory=list)
    web_conflicts: list[LLMConflict] = Field(default_factory=list)
    risk_narrative: str = Field(description="3-5 sentences for the underwriter; reference evidence tags")


def _fmt_mxn(x: float | None) -> str:
    return "n/a" if x is None else f"MXN {x:,.0f}"


def evidence_lines(entity: EntityResolution, wl: WatchlistSection, pf: PortfolioSection | None,
                   cl: ClaimsSection | None, web: WebSection) -> list[str]:
    I, W = "[INTERNAL - HIGH AUTHORITY]", "[WEB - SECONDARY AUTHORITY]"
    out = [f"{I} entity: status={entity.status.value} name={entity.resolved_name} ids={entity.matched_client_ids} "
           f"aliases={entity.matched_names[:8]} method={entity.match_method} score={entity.match_score}"]
    if not wl.flags:
        out.append(f"{I} watchlist: no flags")
    for f in wl.flags:
        out.append(f"{I} watchlist {f.watchlist_id}: {f.flag_type} severity={f.severity} status={f.status} "
                   f"flagged={f.flag_date} resolved={f.resolved_date} binding={f.binding} notes='{f.notes}'")
    if pf:
        out.append(f"{I} portfolio: {pf.total_policies} policies ({pf.active_policies} active), premium "
                   f"{_fmt_mxn(pf.total_premium_mxn)}, sum insured {_fmt_mxn(pf.total_sum_insured_mxn)}, since "
                   f"{pf.first_policy_start}, coverages={pf.coverage_types}, industry={pf.declared_industries or 'NOT DECLARED'}, "
                   f"locations={pf.locations[:3]}")
    if cl:
        out.append(f"{I} claims: {cl.claim_count} claims ({cl.open_claims} open, {cl.disputed_claims} disputed), incurred "
                   f"{_fmt_mxn(cl.total_incurred_mxn)}, portfolio loss ratio {cl.portfolio_loss_ratio}, types={cl.claim_types}")
    for f in web.findings:
        out.append(f"{W} ({'relevant' if f.relevant else 'possibly unrelated'}) {f.title} | {f.url} | {f.snippet[:300]}")
    if web.depth == "skipped":
        out.append(f"{W} web research skipped: {web.depth_reason}")
    elif not web.findings:
        out.append(f"{W} no web results ({web.error or 'empty'})")
    return out


def template_synthesis(entity: EntityResolution, wl: WatchlistSection, pf: PortfolioSection | None,
                       cl: ClaimsSection | None, web: WebSection) -> SynthesisOutput:
    """Deterministic fallback used when no LLM is configured or it fails."""
    name = entity.resolved_name or entity.query
    if pf:
        ind = ", ".join(pf.declared_industries) or "industry not declared"
        summary = (f"{name} ({ind}) has been a client since {pf.first_policy_start} with {pf.total_policies} policies "
                   f"({pf.active_policies} active) located in {', '.join(pf.locations[:2])}"
                   f"{' and others' if len(pf.locations) > 2 else ''}; total written premium {_fmt_mxn(pf.total_premium_mxn)}.")
    elif entity.status.value == "AMBIGUOUS":
        summary = f"'{entity.query}' matches {sum(c.accepted for c in entity.candidates)} distinct legal entities; no single profile can be attributed."
    elif entity.matched_client_ids:
        summary = f"{name} appears only in the watchlist; no policies on record."
    else:
        summary = f"'{entity.query}' is not a current or past client (no internal records found)."
    relevant = [f for f in web.findings if f.relevant]
    if relevant:
        summary += f" Public web sources mention the company ({len(relevant)} relevant result(s), e.g. {relevant[0].url})."
    elif web.depth != "skipped":
        summary += " No relevant public web footprint was found."

    risk = []
    active = [f for f in wl.flags if f.binding and f.status == "activo"]
    if active:
        risk.append("Active watchlist flags: " + "; ".join(f"{f.flag_type} ({f.severity})" for f in active) + ".")
    resolved = [f for f in wl.flags if f.binding and f.status == "resuelto"]
    if resolved:
        risk.append("Resolved flags on record: " + "; ".join(f"{f.flag_type} (resolved {f.resolved_date})" for f in resolved) + ".")
    if cl and cl.claim_count:
        risk.append(f"Claims: {cl.claim_count} ({cl.open_claims} open, {cl.disputed_claims} disputed); portfolio loss ratio "
                    f"{cl.portfolio_loss_ratio:.2f}.")
    elif pf:
        risk.append("No claims recorded against this entity.")
    if not risk:
        risk.append("No internal risk evidence available.")
    return SynthesisOutput(company_summary=summary, risk_narrative=" ".join(risk))


def synthesize(llm, entity, wl, pf, cl, web, usage: LLMUsage) -> tuple[SynthesisOutput, str]:
    """Returns (output, mode) where mode is 'llm' or 'offline'."""
    if getattr(llm, "enabled", False):
        prompt = ("Evidence:\n" + "\n".join(evidence_lines(entity, wl, pf, cl, web)) +
                  "\n\nProduce the JSON profile fields.")
        try:
            out = llm.generate(SYSTEM, prompt, SynthesisOutput, usage)
            if out is not None:
                return out, "llm"
        except Exception:  # network/quota errors must never fail the lookup
            pass
    return template_synthesis(entity, wl, pf, cl, web), "offline"
