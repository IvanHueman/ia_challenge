"""Deterministic orchestrator.

Fixed query sequence (the LLM never decides which tool runs next):

  1. resolve entity        RapidFuzz -> (optional) LLM tie-break
  2. watchlist check       MANDATORY, always runs, even for ambiguous/not-found queries
  3. short-circuit         active + binding + 'crítico' flag => skip web, summary exposure only
  4. portfolio & claims    SQL aggregation (all numbers come from here)
  5. web research          depth calibrated: skipped | light (1 query) | deep (2-3 queries)
  6. synthesis             LLM narrative over authority-tagged evidence (template fallback)
  then deterministic conflicts, confidence and decision.

Each step is timed and recorded in the ExecutionTrace.
"""
from __future__ import annotations

import asyncio
import re
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from src.agent.conflicts import industry_conflicts, watchlist_conflicts, web_vs_watchlist_conflicts
from src.agent.llm import LLMUsage, build_llm
from src.agent.synthesizer import synthesize
from src.config import Settings, get_settings
from src.db.queries import PortfolioDB
from src.resolution import tiebreaker
from src.resolution.matcher import AliasIndex, EntityMatcher, distinctive
from src.resolution.normalize import normalize_name
from src.schemas.confidence import compute_confidence
from src.schemas.decision import decide, is_short_circuit_flag
from src.schemas.models import (
    Authority, Candidate, ClaimsSection, CompanyOverview, Conflict, EntityResolution, EntityStatus,
    ExecutionTrace, MissingInfo, PortfolioSection, Recommendation, SourceRef, StepTrace,
    UnderwritingProfile, WatchlistFlag, WatchlistSection, WebFinding, WebSection,
)
from src.tools.cache import NullCache, SQLiteCache
from src.tools.web_search import SearchError, build_search_provider

_LEGAL_TAIL = re.compile(
    r"[\s,]+(S\.?\s?A\.?\s?P\.?\s?I\.?.*|S\.?\s?A\.?\s?B\.?.*|S\.?\s?A\.?(\s+de\s+C\.?\s?V\.?)?|SACV|SAPI.*|SAB.*|"
    r"S\.?\s?C\.?|S\.?\s+de\s+R\.?\s?L\..*|SRL.*|Instituci[oó]n de Banca M[uú]ltiple)\s*$", re.I)


def display_name(raw: str) -> str:
    """'Grupo Elektra S.A.B. de C.V.' -> 'Grupo Elektra' (for web queries)."""
    return _LEGAL_TAIL.sub("", raw).strip() or raw


class UnderwritingAgent:
    def __init__(self, settings: Settings | None = None, llm=None, search=None, cache=None):
        self.s = settings or get_settings()
        self.cache = cache if cache is not None else SQLiteCache(self.s.sqlite_cache_path, self.s.cache_ttl_hours)
        self.db = PortfolioDB(self.s)
        self.portfolio_ids = self.db.portfolio_client_ids()
        index = AliasIndex.from_rows(self.db.alias_index(), self.portfolio_ids)
        states = {r["client_id"]: r["state"] for r in self.db.client_snapshots(list(self.portfolio_ids))}
        self.matcher = EntityMatcher(index, self.s.match_threshold, self.s.ambiguity_margin, states)
        self.llm = llm if llm is not None else build_llm(self.s, self.cache)
        self.search = search if search is not None else build_search_provider(self.s)

    # ------------------------------------------------------------------ public API
    def lookup(self, query: str, client_id: str | None = None, state: str | None = None) -> UnderwritingProfile:
        t0 = time.perf_counter()
        trace = ExecutionTrace(run_id=uuid.uuid4().hex[:12], started_at=datetime.now(timezone.utc),
                               llm_mode="llm" if getattr(self.llm, "enabled", False) else "offline")
        usage = LLMUsage()

        @contextmanager
        def stage(name: str):
            st = StepTrace(step=name, status="ok", latency_ms=0.0)
            s0 = time.perf_counter()
            try:
                yield st
            except Exception as e:  # a failing step is recorded, the lookup continues degraded
                st.status = "error"
                st.detail = f"{type(e).__name__}: {e}"
                trace.errors.append(f"{name}: {st.detail}")
            finally:
                st.latency_ms = round((time.perf_counter() - s0) * 1000, 1)
                trace.steps.append(st)

        missing: list[MissingInfo] = []

        # 1. ENTITY RESOLUTION ------------------------------------------------
        entity = EntityResolution(query=query, normalized_query=normalize_name(query), status=EntityStatus.NOT_FOUND)
        with stage("1_resolve_entity") as st:
            entity = self._resolve(query, client_id, state, usage)
            st.detail = f"{entity.status.value} via {entity.match_method} score={entity.match_score} ids={entity.matched_client_ids[:5]}"

        # 2. MANDATORY WATCHLIST CHECK ---------------------------------------
        wl = WatchlistSection(checked=False)
        with stage("2_watchlist_check") as st:
            wl = self._watchlist(entity)
            orphan_ids = sorted({f.client_id for f in wl.flags if f.match_basis == "name_alias_orphan_id"} - set(entity.matched_client_ids))
            if orphan_ids and entity.status == EntityStatus.RESOLVED:
                entity.matched_client_ids = sorted(set(entity.matched_client_ids) | set(orphan_ids))
                entity.notes.append(f"Watchlist name sweep attached watchlist-only ClientId(s) {orphan_ids} via alias names")
            st.detail = f"{len(wl.flags)} flag(s), {wl.active_binding_flags} active binding"
        if not wl.checked:
            missing.append(MissingInfo(field="watchlist", reason="Watchlist check failed; compliance status unknown", impact="high"))

        # 3. SHORT-CIRCUIT ----------------------------------------------------
        crit = [f for f in wl.flags if is_short_circuit_flag(f)]
        if crit:
            trace.short_circuit = True
            trace.short_circuit_reason = "; ".join(f"{f.watchlist_id} {f.flag_type} crítico activo" for f in crit)
            trace.steps.append(StepTrace(step="3_short_circuit", status="short_circuit", latency_ms=0.0,
                                         detail=trace.short_circuit_reason))

        # 4. PORTFOLIO & CLAIMS ----------------------------------------------
        pf: PortfolioSection | None = None
        cl: ClaimsSection | None = None
        real_ids = [c for c in entity.matched_client_ids if c in self.portfolio_ids]
        with stage("4_portfolio_claims") as st:
            if entity.status == EntityStatus.RESOLVED and real_ids:
                pf, cl = self._portfolio_claims(real_ids)
                st.detail = f"{pf.total_policies} policies, {cl.claim_count} claims" + (" (summary only: short-circuit)" if crit else "")
            else:
                st.status = "skipped"
                st.detail = "no single resolved portfolio entity"

        # 5. DEPTH-CALIBRATED WEB --------------------------------------------
        web = WebSection(depth="skipped", depth_reason="")
        with stage("5_web_research") as st:
            web = self._web(entity, wl, pf, crit, trace)
            st.detail = f"depth={web.depth} queries={len(web.queries)} findings={len(web.findings)} ({web.depth_reason})"
            if web.depth == "skipped":
                st.status = "skipped"
        trace.web_depth = web.depth

        # 6. SYNTHESIS --------------------------------------------------------
        with stage("6_synthesis") as st:
            synth, mode = synthesize(self.llm, entity, wl, pf, cl, web, usage)
            trace.llm_mode = mode
            st.detail = f"mode={mode}"

        # CONFLICTS / MISSING / CONFIDENCE / DECISION (deterministic) --------
        conflicts: list[Conflict] = []
        conflicts += watchlist_conflicts(wl.flags, self.s.as_of_date, set(real_ids))
        conflicts += industry_conflicts(pf, entity.matched_names)
        conflicts += web_vs_watchlist_conflicts(wl.flags, web.findings)
        conflicts += self._llm_conflicts(synth, pf, wl)
        missing += self._missing(entity, pf, cl, web, synth)

        confidence = compute_confidence(entity, pf, cl, wl, web, conflicts)
        action, rules, conditions = decide(entity, wl, cl, conflicts, confidence, synth.web_red_flags)

        industry, ind_src = None, "unknown"
        if pf and pf.declared_industries:
            industry, ind_src = next(iter(pf.declared_industries)), "internal_portfolio"
        elif synth.web_industry:
            industry, ind_src = synth.web_industry, "web"
        overview = CompanyOverview(
            summary=synth.company_summary, industry=industry, industry_source=ind_src,
            public_company_detected=synth.public_company, web_red_flags=synth.web_red_flags,
            sources=([SourceRef(source="portfolio", authority=Authority.INTERNAL, reference=f"ClientId {', '.join(real_ids)}")] if pf else [])
            + [SourceRef(source="web", authority=Authority.WEB, reference=f.url) for f in web.findings if f.relevant][:5]
            + [SourceRef(source="llm" if mode == "llm" else "computed",
                         authority=Authority.LLM if mode == "llm" else Authority.DERIVED,
                         reference=f"synthesis:{mode}")],
        )

        trace.llm_calls, trace.llm_tokens_in, trace.llm_tokens_out = usage.calls, usage.tokens_in, usage.tokens_out
        trace.cache_hits += usage.cache_hits
        trace.est_cost_usd = round(trace.est_cost_usd + usage.cost_usd, 6)
        trace.total_latency_ms = round((time.perf_counter() - t0) * 1000, 1)

        return UnderwritingProfile(
            query=query, as_of_date=self.s.as_of_date, generated_at=datetime.now(timezone.utc),
            entity=entity, company_overview=overview, watchlist=wl, portfolio=pf, claims=cl, web=web,
            conflicts=conflicts, missing_information=missing, confidence=confidence,
            recommendation=Recommendation(action=action, fired_rules=rules, conditions=conditions,
                                          narrative=synth.risk_narrative),
            trace=trace,
        )

    async def lookup_async(self, query: str, sem: asyncio.Semaphore, **kw) -> UnderwritingProfile:
        async with sem:
            # The pipeline is I/O-bound (web, LLM) but uses sync SDKs; threads give real concurrency.
            return await asyncio.to_thread(self.lookup, query, **kw)

    async def batch(self, items: list[dict], concurrency: int | None = None, on_done=None) -> list[UnderwritingProfile | dict]:
        sem = asyncio.Semaphore(concurrency or self.s.batch_concurrency)

        async def one(item: dict):
            try:
                res = await self.lookup_async(item["name"], sem, client_id=item.get("client_id"), state=item.get("state"))
            except Exception as e:  # one bad company must not kill a 500-company batch
                res = {"query": item["name"], "error": f"{type(e).__name__}: {e}"}
            if on_done:
                on_done(res)
            return res

        return await asyncio.gather(*(one(i) for i in items))

    # ------------------------------------------------------------------ steps
    def _resolve(self, query: str, client_id: str | None, state: str | None, usage: LLMUsage) -> EntityResolution:
        m = self.matcher.match(query, state_hint=state, client_id=client_id)
        all_ids = sorted(m.id_scores, key=lambda c: -m.id_scores[c])[:15]
        snaps = {s["client_id"]: s for s in self.db.client_snapshots(all_ids)}
        accepted = set(m.accepted_ids)
        status, method, tiebreak_used = m.status, m.method, False
        notes = list(m.notes)

        # Stage 2: LLM tie-break only when needed (ambiguous / acronym / weak fuzzy).
        if m.needs_tiebreak and getattr(self.llm, "enabled", False) and m.accepted_ids:
            cands = [{"client_id": c, "names": list(self.matcher.idx.names_by_id[c]), "state": snaps.get(c, {}).get("state"),
                      "policies": snaps.get(c, {}).get("policies", 0), "industry": snaps.get(c, {}).get("industry"),
                      "score": round(m.id_scores.get(c, 0), 1)} for c in all_ids]
            try:
                d = self.llm.generate(tiebreaker.SYSTEM, tiebreaker.build_prompt(query, cands), tiebreaker.TiebreakDecision, usage)
            except Exception as e:
                d = None
                notes.append(f"LLM tie-break failed ({type(e).__name__}); deterministic result kept")
            if d is not None:
                tiebreak_used = True
                picked = {c for c in d.same_entity_client_ids if c in m.id_scores}  # never accept invented ids
                real_picked = {c for c in picked if c in self.portfolio_ids}
                notes.append(f"LLM tie-break: {d.reasoning}")
                if picked and not d.ambiguous and len(real_picked) <= 1:
                    accepted, status, method = picked, "RESOLVED", "llm_confirmed"
                elif not picked and method != "exact_normalized":
                    accepted, status = set(), "NOT_FOUND"
                    notes.append("LLM rejected all fuzzy candidates")
        elif m.needs_tiebreak and not getattr(self.llm, "enabled", False):
            notes.append("LLM tie-break unavailable (offline); deterministic result kept")

        names = []
        for c in accepted:
            names += list(self.matcher.idx.names_by_id[c])
        counts = {}
        for c in accepted:
            for n, k in self.matcher.idx.names_by_id[c].items():
                counts[n] = counts.get(n, 0) + k
        resolved_name = max(counts, key=counts.get) if counts and status == "RESOLVED" else None

        candidates = []
        for c in all_ids:
            s = snaps.get(c, {})
            candidates.append(Candidate(
                client_id=c, names=sorted(self.matcher.idx.names_by_id[c])[:8], best_score=round(m.id_scores[c], 1),
                state=s.get("state"), policies=s.get("policies", 0) or 0, premium_mxn=s.get("premium_mxn", 0) or 0,
                accepted=c in accepted,
                reason=("accepted" if c in accepted else m.rejected_reasons.get(c, "not selected")) +
                       ("" if c in self.portfolio_ids else " (watchlist-only id)")))
        if status == "AMBIGUOUS":
            notes.append("Profile NOT attributed to any single candidate; pass --client-id or --state to disambiguate")
        return EntityResolution(
            query=query, normalized_query=m.normalized_query, status=EntityStatus(status), resolved_name=resolved_name,
            matched_client_ids=sorted(accepted), matched_names=sorted(set(names)), match_score=m.score,
            match_method=method, candidates=candidates, llm_tiebreak_used=tiebreak_used, notes=notes)

    def _watchlist(self, entity: EntityResolution) -> WatchlistSection:
        ids = list(entity.matched_client_ids)
        binding_entity = entity.status == EntityStatus.RESOLVED
        flags: dict[str, WatchlistFlag] = {}
        for r in self.db.watchlist_by_ids(ids):
            basis = "client_id" if r["client_id"] in self.portfolio_ids else "name_alias_orphan_id"
            flags[r["watchlist_id"]] = self._flag(r, basis, binding_entity)
        # Name sweep: catches the PEMEX-style trap (different ClientId, same entity) and homonyms.
        norms = sorted({normalize_name(n) for n in entity.matched_names} | ({entity.normalized_query} if entity.normalized_query else set()))
        for r in self.db.watchlist_by_normalized_names(norms):
            if r["watchlist_id"] in flags:
                continue
            if r["client_id"] not in self.portfolio_ids:
                flags[r["watchlist_id"]] = self._flag(r, "name_alias_orphan_id", binding_entity)
            else:
                flags[r["watchlist_id"]] = self._flag(r, "homonym_different_client_id", False)
        fl = sorted(flags.values(), key=lambda f: f.flag_date)
        sev_rank = {"crítico": 3, "alto": 2, "medio": 1, "bajo": 0}
        active = [f for f in fl if f.binding and f.status == "activo"]
        return WatchlistSection(
            checked=True, flags=fl, active_binding_flags=len(active),
            highest_active_severity=max((f.severity for f in active), key=sev_rank.get, default=None),
            sources=[SourceRef(source="watchlist", authority=Authority.INTERNAL,
                               reference=f"{f.watchlist_id} (ClientId {f.client_id}, {f.match_basis})") for f in fl]
            or [SourceRef(source="watchlist", authority=Authority.INTERNAL, reference=f"no rows for ids={ids} names={norms[:5]}")],
        )

    @staticmethod
    def _flag(r: dict, basis: str, binding: bool) -> WatchlistFlag:
        return WatchlistFlag(watchlist_id=r["watchlist_id"], client_id=r["client_id"], client_name=r["client_name"],
                             flag_type=r["flag_type"], severity=r["severity"], status=r["status"], flag_date=r["flag_date"],
                             resolved_date=r["resolved_date"], notes=r["notes"], match_basis=basis, binding=binding)

    def _portfolio_claims(self, ids: list[str]) -> tuple[PortfolioSection, ClaimsSection]:
        p = self.db.portfolio_summary(ids, self.s.as_of_date)
        c = self.db.claims_summary(ids)
        years = 0.0
        if p["first_policy_start"]:
            end = min(p["last_policy_end"], self.s.as_of_date)
            years = round(max((end - p["first_policy_start"]).days, 0) / 365.25, 2)
        ref = f"ClientId {', '.join(ids)}"
        pf = PortfolioSection(
            total_policies=p["total_policies"], active_policies=p["active_policies"],
            total_premium_mxn=round(p["total_premium_mxn"], 2), active_premium_mxn=round(p["active_premium_mxn"], 2),
            total_sum_insured_mxn=round(p["total_sum_insured_mxn"], 2), active_sum_insured_mxn=round(p["active_sum_insured_mxn"], 2),
            first_policy_start=p["first_policy_start"], last_policy_end=p["last_policy_end"], relationship_years=years,
            coverage_types=p["coverage_types"], declared_industries=p["declared_industries"],
            industry_missing_pct=round(p["industry_null_rows"] / max(p["total_policies"], 1), 3),
            locations=p["locations"], policies_by_year=p["policies_by_year"],
            sources=[SourceRef(source="portfolio", authority=Authority.INTERNAL, reference=f"portfolio_mexico.csv {ref}")])
        cl = ClaimsSection(
            claim_count=c["claim_count"], open_claims=c["open_claims"], disputed_claims=c["disputed_claims"],
            closed_claims=c["closed_claims"], total_incurred_mxn=round(c["total_incurred_mxn"], 2),
            total_reserved_mxn=round(c["total_reserved_mxn"], 2),
            avg_claim_loss_ratio=round(c["avg_claim_loss_ratio"], 4) if c["avg_claim_loss_ratio"] is not None else None,
            max_claim_loss_ratio=c["max_claim_loss_ratio"],
            portfolio_loss_ratio=round(c["total_incurred_mxn"] / p["total_premium_mxn"], 4) if p["total_premium_mxn"] else None,
            claim_frequency=round(c["claim_count"] / p["total_policies"], 4) if p["total_policies"] else None,
            first_claim_date=c["first_claim_date"], last_claim_date=c["last_claim_date"], claim_types=c["claim_types"],
            sources=[SourceRef(source="claims", authority=Authority.INTERNAL, reference=f"claims.csv {ref}")])
        return pf, cl

    def _plan_web(self, entity, wl, pf, crit) -> tuple[str, str, list[str]]:
        """Depth calibration. Returns (depth, reason, queries)."""
        if crit:
            return "skipped", "short-circuit: active critical watchlist flag decides the outcome", []
        if entity.status == EntityStatus.AMBIGUOUS:
            return "skipped", "entity ambiguous: web results could not be attributed to one legal entity", []
        base = display_name(entity.resolved_name or entity.query)
        q_profile = f'"{base}" empresa México'
        q_news = f'"{base}" México demanda OR sanción OR fraude OR multa OR concurso mercantil'
        if entity.status == EntityStatus.NOT_FOUND:
            return "deep", "net-new company: no internal history", [q_profile, q_news, f'"{base}" giro sector actividad']
        reasons, queries = [], [q_profile]
        if not (pf and pf.declared_industries):
            reasons.append("industry missing internally")
            queries.append(f'"{base}" giro sector actividad')
        resolved = [f for f in wl.flags if f.binding and f.status == "resuelto"]
        if resolved:
            reasons.append("resolved watchlist flag(s) need news verification")
            queries.append(q_news)
        elif wl.active_binding_flags:
            reasons.append("active non-critical flag(s)")
            queries.append(q_news)
        if reasons:
            return "deep", "; ".join(reasons), list(dict.fromkeys(queries))[:3]
        return "light", "internal data complete and clean", [q_profile]

    def _web(self, entity, wl, pf, crit, trace: ExecutionTrace) -> WebSection:
        depth, reason, queries = self._plan_web(entity, wl, pf, crit)
        if queries and self.search.name == "none":
            # Report honestly what *would* have run; confidence treats this as missing corroboration.
            return WebSection(depth="skipped", depth_reason=f"web disabled by configuration (planned: {depth} - {reason})",
                              queries=[], error="web search disabled (SEARCH_PROVIDER=none)")
        web = WebSection(depth=depth, depth_reason=reason, queries=queries, provider=self.search.name if queries else None)
        # A result is "relevant" if it contains every distinctive token of ANY known alias
        # (so "Volaris" news counts for "Controladora Vuela Compañía de Aviación").
        alias_norms = {normalize_name(n) for n in entity.matched_names} | {normalize_name(entity.query)}
        key_sets = [distinctive(n) or set(n.split()) for n in alias_norms if n]
        errors = []
        seen = set()
        for q in queries:
            key = self.cache.make_key(self.search.name, q, self.s.search_max_results)
            rows = self.cache.get("web", key)
            if rows is not None:
                trace.cache_hits += 1
            else:
                trace.cache_misses += 1
                try:
                    rows = [r.__dict__ for r in self.search.search(q, self.s.search_max_results)]
                    trace.web_queries += 1
                    trace.est_cost_usd += self.search.cost_per_query
                    self.cache.set("web", key, rows)
                except (SearchError, Exception) as e:  # degrade, never crash
                    errors.append(f"{type(e).__name__}: {e}"[:200])
                    continue
            for r in rows:
                if r["url"] in seen:
                    continue
                seen.add(r["url"])
                text_tokens = set(normalize_name(r["title"] + " " + r["snippet"]).split())
                web.findings.append(WebFinding(query=q, title=r["title"], url=r["url"], snippet=r["snippet"],
                                               relevant=any(k <= text_tokens for k in key_sets),
                                               provider=self.search.name))
        if errors:
            web.error = " | ".join(errors)
        return web

    def _llm_conflicts(self, synth, pf, wl) -> list[Conflict]:
        out = [Conflict(field=c.field, internal_claim=c.internal_claim, external_claim=c.external_claim,
                        authority_winner="unresolved" if "watchlist" in c.field.lower() else "internal",
                        reasoning=c.reasoning, detected_by="llm") for c in synth.web_conflicts]
        if synth.web_industry and pf and pf.declared_industries:
            internal = next(iter(pf.declared_industries))
            if normalize_name(internal) not in normalize_name(synth.web_industry) and \
                    normalize_name(synth.web_industry) not in normalize_name(internal) and \
                    not any(c.field == "industry" and c.detected_by == "llm" for c in out):
                out.append(Conflict(field="industry", internal_claim=f"portfolio declares '{internal}'",
                                    external_claim=f"web suggests '{synth.web_industry}'", authority_winner="internal",
                                    detected_by="rule", reasoning="Internal declaration is authoritative for rating; web view shown for review."))
        return out

    def _missing(self, entity, pf, cl, web, synth) -> list[MissingInfo]:
        m = []
        if entity.status == EntityStatus.NOT_FOUND:
            m.append(MissingInfo(field="internal_history", reason="No portfolio, claims or watchlist record matched", impact="high"))
        if entity.status == EntityStatus.AMBIGUOUS:
            m.append(MissingInfo(field="entity_identity", reason="Several legal entities share the name; RFC/ClientId needed", impact="high"))
        if entity.status == EntityStatus.RESOLVED and not pf:
            m.append(MissingInfo(field="portfolio", reason="Entity exists only in the watchlist; no exposure data", impact="high"))
        if pf and not pf.declared_industries:
            m.append(MissingInfo(field="industry", reason="Industry is null in every policy row" +
                                 (f"; web suggests '{synth.web_industry}' (unverified)" if synth.web_industry else ""), impact="medium"))
        elif pf and pf.industry_missing_pct > 0:
            m.append(MissingInfo(field="industry", reason=f"Industry null in {pf.industry_missing_pct:.0%} of policy rows", impact="low"))
        if pf and pf.active_policies == 0:
            m.append(MissingInfo(field="active_policies", reason=f"No policy in force at {self.s.as_of_date}; last ended {pf.last_policy_end}", impact="low"))
        if cl and cl.claim_count == 0 and pf:
            m.append(MissingInfo(field="claims", reason="No claims recorded (could be clean history or short tenure)", impact="low"))
        if web.depth != "skipped":
            if web.error and not web.findings:
                m.append(MissingInfo(field="web", reason=f"Web research failed: {web.error[:150]}", impact="medium"))
            elif not any(f.relevant for f in web.findings):
                m.append(MissingInfo(field="public_footprint", reason="No web result clearly refers to this company", impact="medium"))
        return m
