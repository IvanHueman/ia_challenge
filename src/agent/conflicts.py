"""Rule-based conflict detection. Conflicts are surfaced, never silently resolved.

Each rule produces a `Conflict` with an explicit ``authority_winner``:
  internal   - internal data is authoritative and wins, but the disagreement is shown
  external   - only used when internal data is demonstrably stale (not used by rules today)
  unresolved - cannot be settled automatically; a human must look (lowers confidence)
"""
from __future__ import annotations

import re
from datetime import date

from src.resolution.normalize import normalize_name, strip_accents
from src.schemas.models import Conflict, PortfolioSection, WatchlistFlag, WebFinding

ONGOING_TERMS = re.compile(r"\b(en curso|(?<!impacto )activo|pendientes?|monitorear|verificar estado|no renovar)\b", re.I)
CLOSED_TERMS = re.compile(r"\b(resuelt[oa]|regularizad[oa]|cerrado|sin impacto activo)\b", re.I)
YEAR = re.compile(r"\b(20[0-3]\d)\b")

# Words in a company name that imply a sector, vs the declared `industry` column.
NAME_SECTOR_HINTS = {
    "agroindustrias": {"Agricultura", "Alimentos y Bebidas"},
    "transportes": {"Transporte y Logística"},
    "constructora": {"Construcción", "Inmobiliaria"},
    "inmobiliaria": {"Inmobiliaria", "Construcción"},
    "tecnologias": {"Tecnología", "Servicios Profesionales"},
    "banco": {"Servicios Financieros"},
}
# Adverse-news vocabulary per watchlist flag type (Spanish + English)
ADVERSE_TERMS = {
    "sancion_regulatoria": r"sanci[oó]n|multa|sancionad|sanction|fine",
    "investigacion_fraude": r"fraude|investigaci[oó]n|irregularidad|fraud|probe",
    "litigio_activo": r"demanda|litigio|juicio|lawsuit|litigation",
    "pago_incumplido": r"impago|incumpl|default|adeudo",
    "riesgo_crediticio": r"calificaci[oó]n|rebaja|downgrade|reestructura|concurso mercantil|deuda",
    "persona_politicamente_expuesta": r"pol[ií]tic|funcionario|PEP",
}


def watchlist_conflicts(flags: list[WatchlistFlag], as_of: date, portfolio_ids: set[str]) -> list[Conflict]:
    out: list[Conflict] = []
    for f in flags:
        if not f.binding:
            continue
        ref = f"watchlist {f.watchlist_id}"
        if f.status == "resuelto":
            if f.resolved_date and f.resolved_date > as_of:
                out.append(Conflict(field=f"{ref}.resolved_date", internal_claim=f"status=resuelto",
                                    external_claim=f"resolved_date={f.resolved_date} is after as-of date {as_of}",
                                    authority_winner="unresolved", detected_by="rule",
                                    reasoning="A future resolution date cannot be verified; treat the flag as possibly still open."))
            if ONGOING_TERMS.search(f.notes):
                out.append(Conflict(field=f"{ref}.status", internal_claim="status=resuelto",
                                    external_claim=f"notes describe an ongoing matter: '{f.notes}'",
                                    authority_winner="unresolved", detected_by="rule",
                                    reasoning="Status field and free-text notes disagree; notes may be stale or status mis-set."))
            years = [int(y) for y in YEAR.findall(f.notes)]
            if f.resolved_date and years and max(years) > f.resolved_date.year:
                out.append(Conflict(field=f"{ref}.resolved_date", internal_claim=f"resolved_date={f.resolved_date}",
                                    external_claim=f"notes reference events in {max(years)}: '{f.notes}'",
                                    authority_winner="unresolved", detected_by="rule",
                                    reasoning="Notes describe activity after the recorded resolution date."))
            if f.resolved_date and f.resolved_date < f.flag_date:
                out.append(Conflict(field=f"{ref}.resolved_date", internal_claim=f"flag_date={f.flag_date}",
                                    external_claim=f"resolved_date={f.resolved_date}", authority_winner="unresolved",
                                    detected_by="rule", reasoning="Resolution precedes the flag date."))
        elif CLOSED_TERMS.search(f.notes):
            out.append(Conflict(field=f"{ref}.status", internal_claim="status=activo",
                                external_claim=f"notes suggest closure: '{f.notes}'", authority_winner="unresolved",
                                detected_by="rule", reasoning="Flag is active but notes describe it as closed/regularized."))
        if f.match_basis == "name_alias_orphan_id":
            out.append(Conflict(field=f"{ref}.client_id", internal_claim=f"watchlist ClientId={f.client_id} (absent from portfolio)",
                                external_claim=f"portfolio ClientId(s) for the same name: {sorted(portfolio_ids)}",
                                authority_winner="internal", detected_by="rule",
                                reasoning="Matched by name/alias; portfolio ClientId treated as master. The flag is attributed "
                                          "to the entity (compliance-conservative) and the id mismatch should be fixed at source."))
    return out


def industry_conflicts(portfolio: PortfolioSection | None, names: list[str]) -> list[Conflict]:
    out: list[Conflict] = []
    if not portfolio:
        return out
    inds = list(portfolio.declared_industries)
    if len(inds) > 1:
        out.append(Conflict(field="industry", internal_claim=f"declared industries: {portfolio.declared_industries}",
                            external_claim="multiple industries across policies of the same entity",
                            authority_winner="unresolved", detected_by="rule",
                            reasoning="Policies disagree on the client's industry."))
    if inds:
        declared = inds[0]
        tokens = {t for n in names for t in normalize_name(n).split()}
        for tok, sectors in NAME_SECTOR_HINTS.items():
            if tok in tokens and declared not in sectors:
                out.append(Conflict(field="industry", internal_claim=f"declared industry '{declared}' (portfolio)",
                                    external_claim=f"company name contains '{tok}', implying {sorted(sectors)}",
                                    authority_winner="internal", detected_by="rule",
                                    reasoning="Declared industry kept as authoritative, but it does not fit the trade name; "
                                              "verify the activity before rating."))
                break
        agri = portfolio.coverage_types.get("Agrícola", 0)
        # only meaningful with enough policies to speak of a "mix"
        if portfolio.total_policies >= 5 and agri / portfolio.total_policies >= 0.4 and declared not in {"Agricultura", "Alimentos y Bebidas"}:
            out.append(Conflict(field="industry", internal_claim=f"declared industry '{declared}'",
                                external_claim=f"{agri}/{portfolio.total_policies} policies are 'Agrícola' coverage",
                                authority_winner="internal", detected_by="rule",
                                reasoning="Coverage mix implies agricultural exposure not reflected in the declared industry."))
    return out


def web_vs_watchlist_conflicts(flags: list[WatchlistFlag], findings: list[WebFinding]) -> list[Conflict]:
    """Cheap keyword check: resolved flag + relevant adverse web snippet of the same kind."""
    out: list[Conflict] = []
    for f in flags:
        if not (f.binding and f.status == "resuelto"):
            continue
        pat = re.compile(ADVERSE_TERMS.get(f.flag_type, r"$^"), re.I)
        hits = [w for w in findings if w.relevant and pat.search(strip_accents(w.title + " " + w.snippet))]
        if hits:
            out.append(Conflict(field=f"watchlist {f.watchlist_id}.status", internal_claim=f"{f.flag_type} marked resuelto on {f.resolved_date}",
                                external_claim=f"web mentions related adverse terms: {hits[0].title} ({hits[0].url})",
                                authority_winner="unresolved", detected_by="rule",
                                reasoning="Internal record is authoritative on status, but recent public reporting may indicate "
                                          "the matter is not closed; keyword match only, needs human review."))
    return out
