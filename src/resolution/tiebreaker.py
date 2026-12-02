"""Stage-2 LLM tie-breaker.

Called only when Stage 1 is ambiguous, matched by acronym, or matched with a
weak fuzzy score. The LLM sees the query and a compact description of each
candidate (names, state, policy count, industry) and must say which ClientIds
are the *same legal entity* as the query. It may abstain (``ambiguous=true``);
identical names in different states are expected to remain ambiguous because
nothing in the query distinguishes them.
"""
from __future__ import annotations

from pydantic import BaseModel, Field

SYSTEM = (
    "You are an entity-resolution assistant for a Mexican insurance company. "
    "Decide which internal client records refer to the SAME legal entity as the user's query. "
    "Consider legal names, trade names (e.g. Volaris = Controladora Vuela Compañía de Aviación), "
    "acronyms (e.g. PEMEX = Petróleos Mexicanos), and typos. Different ClientIds are different "
    "legal entities (like different RFCs) unless evidence says otherwise. If the query cannot "
    "distinguish between candidates (e.g. identical names in different states), set ambiguous=true. "
    "Never invent ClientIds. Answer only with JSON."
)


class TiebreakDecision(BaseModel):
    same_entity_client_ids: list[str] = Field(description="ClientIds that are the same legal entity as the query")
    ambiguous: bool = Field(description="True if the query cannot be uniquely resolved among the candidates")
    reasoning: str


def build_prompt(query: str, candidates: list[dict]) -> str:
    lines = [f'Query: "{query}"', "Candidates:"]
    for c in candidates:
        lines.append(
            f"- ClientId={c['client_id']} | names={c['names'][:6]} | state={c.get('state')} | "
            f"policies={c.get('policies', 0)} | industry={c.get('industry')} | fuzzy_score={c.get('score')}"
        )
    return "\n".join(lines)
