"""Stage-1 deterministic entity resolution with RapidFuzz.

Search space: every distinct normalized name in the ``aliases`` table (all three
sources). Pipeline:

1. normalize the query (same function as the DB build)
2. score every distinct normalized name with ``combined = (token_set_ratio + WRatio) / 2``
   and a *distinctive-token guard* (see ``_score``)
3. exact normalized hits win outright; otherwise keep everything within
   ``ambiguity_margin`` of the best score
4. acronym pass ("PEMEX" -> "petroleos mexicanos") when the query is one token
5. group accepted names into ClientIds and decide RESOLVED / AMBIGUOUS / NOT_FOUND

ClientId semantics (verified on the data): each ClientId lives in exactly one
state and has at most one industry, so it behaves like an RFC = one legal
entity. Two *portfolio* ClientIds are therefore never merged automatically.
The exception is "orphan" ids that exist only in the watchlist (e.g.
``FAMS000002A1`` for PEMEX): they are data-entry duplicates of a portfolio
client and are merged into the portfolio id that shares the name.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from src.resolution.normalize import is_acronym_of, legal_form, normalize_name, strip_accents

# Business-line words that appear in hundreds of names ("Transportes X",
# "Grupo Y"). Matching only on these is not evidence of the same company.
GENERIC_TOKENS = {
    "grupo", "corporativo", "transportes", "servicios", "industrias", "comercializadora",
    "distribuidora", "constructora", "desarrollos", "inmobiliaria", "inversiones",
    "productos", "soluciones", "tecnologias", "agroindustrias", "compania", "de", "del",
    "la", "las", "los", "y", "el", "mexico", "mexicana", "mexicano", "holding", "controladora",
}


def distinctive(tokens: str) -> set[str]:
    return {t for t in tokens.split() if t not in GENERIC_TOKENS}


def _score(qn: str, cand: str) -> float:
    """Combined fuzzy score in [0, 100].

    token_set_ratio is robust to word order and to missing words ("Beta" vs
    "Distribuidora Beta"); WRatio adds partial/length-aware matching. The guard
    caps the score when the *distinctive* tokens disagree, so "Transportes
    Castillo" does not match "Transportes Norteña" on the shared generic word.
    """
    if qn == cand:
        return 100.0
    combined = (fuzz.token_set_ratio(qn, cand) + fuzz.WRatio(qn, cand)) / 2
    dq, dc = distinctive(qn), distinctive(cand)
    if dq and dc:
        dsim = fuzz.token_set_ratio(" ".join(sorted(dq)), " ".join(sorted(dc)))
        if dsim < 80:
            combined = min(combined, dsim)
    elif dq and not dc:
        combined = min(combined, 60.0)  # query has a distinctive word the candidate lacks entirely
    return combined


@dataclass
class AliasIndex:
    """In-memory view of the aliases table, built once per process."""
    by_norm: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))       # norm -> ids
    names_by_id: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))  # id -> raw name counts
    norms_by_id: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    portfolio_ids: set[str] = field(default_factory=set)

    @classmethod
    def from_rows(cls, rows: list[dict], portfolio_ids: set[str]) -> "AliasIndex":
        idx = cls(portfolio_ids=portfolio_ids)
        for r in rows:
            idx.by_norm[r["normalized_name"]].add(r["client_id"])
            idx.names_by_id[r["client_id"]][r["client_name"]] += r["n_rows"]
            idx.norms_by_id[r["client_id"]].add(r["normalized_name"])
        return idx


@dataclass
class MatchResult:
    query: str
    normalized_query: str
    status: str                                   # RESOLVED | AMBIGUOUS | NOT_FOUND
    accepted_ids: list[str]
    method: str
    score: float
    id_scores: dict[str, float]                   # every candidate id above threshold -> best score
    rejected_reasons: dict[str, str]
    needs_tiebreak: bool
    notes: list[str]


class EntityMatcher:
    def __init__(self, index: AliasIndex, threshold: float = 75.0, margin: float = 4.0,
                 states: dict[str, str] | None = None):
        self.idx = index
        self._state = states or {}  # ClientId -> state, used for optional state hints
        self.threshold = threshold
        self.margin = margin
        self._norms = list(index.by_norm.keys())

    def match(self, query: str, state_hint: str | None = None, client_id: str | None = None) -> MatchResult:
        qn = normalize_name(query)
        notes: list[str] = []
        if client_id:  # explicit override from the caller (batch files may carry ids)
            ok = client_id in self.idx.names_by_id
            return MatchResult(query, qn, "RESOLVED" if ok else "NOT_FOUND", [client_id] if ok else [],
                               "manual_client_id", 100.0 if ok else 0.0, {client_id: 100.0} if ok else {}, {},
                               False, ["ClientId supplied explicitly by caller"])
        if not qn:
            return MatchResult(query, qn, "NOT_FOUND", [], "none", 0.0, {}, {}, False, ["Empty query after normalization"])

        scored = [(n, _score(qn, n)) for n in self._norms]
        hits = [(n, s) for n, s in scored if s >= self.threshold]

        id_scores: dict[str, float] = {}
        for n, s in hits:
            for cid in self.idx.by_norm[n]:
                id_scores[cid] = max(id_scores.get(cid, 0.0), s)

        method = "fuzzy"
        exact = [n for n, s in hits if n == qn]
        if exact:
            method = "exact_normalized"
            accepted = set(self.idx.by_norm[qn])
            best = 100.0
        elif hits:
            best = max(s for _, s in hits)
            accepted = {cid for cid, s in id_scores.items() if s >= best - self.margin}
        else:
            best, accepted = 0.0, set()

        # Acronym pass: only for single-token queries and only if fuzzy did not find a strong hit.
        acronym_ids: set[str] = set()
        if " " not in qn and best < 95:
            for n in self._norms:
                if is_acronym_of(qn, n):
                    acronym_ids |= self.idx.by_norm[n]
            for cid in acronym_ids:
                id_scores[cid] = max(id_scores.get(cid, 0.0), 80.0)
        if acronym_ids and not accepted:
            accepted, method, best = acronym_ids, "acronym", 80.0
            notes.append(f"'{query}' matched as an acronym of the candidate names; requires confirmation")
        elif acronym_ids - accepted:
            notes.append("Acronym expansion produced additional candidates: " + ", ".join(sorted(acronym_ids - accepted)))

        rejected = {cid: f"score {s:.1f} below best {best:.1f} - margin {self.margin}"
                    for cid, s in id_scores.items() if cid not in accepted}

        if not accepted:
            return MatchResult(query, qn, "NOT_FOUND", [], "none", best, id_scores, rejected, False,
                               notes + ["No internal record above the match threshold"])

        # Legal-form narrowing: if the user typed a legal form (S.C., S.A.P.I., ...),
        # prefer ids that have at least one name variant with the same base form.
        qform = legal_form(query)
        if qform and len(accepted) > 1:
            same_form = {c for c in accepted if qform in {legal_form(n) for n in self.idx.names_by_id[c]}}
            if same_form and same_form != accepted:
                notes.append(f"Narrowed {len(accepted)} candidates to {len(same_form)} with legal form '{qform}'")
                for c in accepted - same_form:
                    rejected[c] = f"legal form differs from query ('{qform}')"
                accepted = same_form

        status, accepted, extra_notes = self._cluster(accepted, state_hint)
        notes += extra_notes
        needs_tiebreak = status == "AMBIGUOUS" or method == "acronym" or (method == "fuzzy" and best < 90)
        return MatchResult(query, qn, status, sorted(accepted), method, round(best, 1), id_scores, rejected,
                           needs_tiebreak, notes)

    def _cluster(self, accepted: set[str], state_hint: str | None) -> tuple[str, set[str], list[str]]:
        notes = []
        real = {c for c in accepted if c in self.idx.portfolio_ids}
        orphans = accepted - real
        if orphans:
            notes.append("Watchlist-only ClientIds (not present in portfolio) merged by name: " + ", ".join(sorted(orphans)))
        if state_hint and len(real) > 1:
            # state is a per-ClientId attribute; the caller can narrow homonyms with it
            hint = strip_accents(state_hint).lower()
            narrowed = {c for c in real if hint in strip_accents(self._state.get(c, "")).lower()}
            if narrowed:
                notes.append(f"Narrowed homonym candidates with state hint '{state_hint}'")
                real = narrowed
            else:
                notes.append(f"State hint '{state_hint}' matched no candidate; hint ignored")
        if len(real) > 1:
            notes.append(f"{len(real)} distinct portfolio ClientIds (distinct legal entities) share this name")
            return "AMBIGUOUS", real | orphans, notes
        return "RESOLVED", real | orphans, notes
