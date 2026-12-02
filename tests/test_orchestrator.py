"""Short-circuit, mandatory watchlist, depth calibration and conflicts end-to-end."""
from src.schemas.models import RecommendedAction as A
from src.tools.web_search import SearchResult


def test_short_circuit_skips_web(agent, fake_search):
    p = agent.lookup("Petróleos Mexicanos")
    assert p.trace.short_circuit is True
    assert p.web.depth == "skipped" and fake_search.calls == []
    assert p.recommendation.action == A.ESCALATE_COMPLIANCE  # crítico sanción -> compliance
    # exposure is still quantified
    assert p.portfolio is not None and p.portfolio.total_policies == 5
    # both PEMEX flags (two different ClientIds) are attributed to the entity
    assert {f.watchlist_id for f in p.watchlist.flags if f.binding} == {"WL-0001", "WL-0002"}
    assert any(c.field.endswith("client_id") for c in p.conflicts)


def test_critical_fraud_declines(agent):
    p = agent.lookup("Productos Lagunera S.A.P.I. de C.V.", state="Nuevo León")
    assert p.entity.matched_client_ids == ["YEZG340662Z6Z"]
    assert p.trace.short_circuit
    assert p.recommendation.action == A.DECLINE


def test_ambiguous_still_surfaces_candidate_flags(agent):
    # Two SAPI homonyms; one carries an active critical fraud flag -> shown, not attributed, not short-circuited
    p = agent.lookup("Productos Lagunera S.A.P.I. de C.V.")
    assert p.entity.status.value == "AMBIGUOUS"
    flag = next(f for f in p.watchlist.flags if f.watchlist_id == "WL-0026")
    assert flag.binding is False and p.trace.short_circuit is False
    assert any("WL-0026" in r for r in p.recommendation.fired_rules)


def test_watchlist_runs_even_when_not_found(agent):
    p = agent.lookup("Empresa Inexistente Totalmente Nueva")
    assert p.entity.status.value == "NOT_FOUND"
    assert p.watchlist.checked is True
    assert p.web.depth == "deep"
    assert p.recommendation.action == A.REFER_UNDERWRITER
    assert p.confidence.level == "LOW"


def test_light_web_for_clean_complete_client(agent, fake_search):
    p = agent.lookup("Grupo Bimbo")
    if p.portfolio.declared_industries and not p.watchlist.flags:
        assert p.web.depth == "light" and len(fake_search.calls) == 1


def test_resolved_flag_triggers_deep_web_and_conflict(settings):
    from src.agent.orchestrator import UnderwritingAgent
    from src.tools.cache import NullCache
    from tests.conftest import FakeSearch

    search = FakeSearch({"demanda": [SearchResult("Volaris enfrenta nueva demanda colectiva", "https://news.example/v",
                                                  "Pasajeros presentan demanda contra Volaris en 2026")]})
    p = UnderwritingAgent(settings, search=search, cache=NullCache()).lookup("Volaris")
    assert p.web.depth == "deep"
    fields = [c.field for c in p.conflicts]
    assert any("WL-0006" in f for f in fields)
    assert any(c.detected_by == "rule" and "web mentions" in c.external_claim for c in p.conflicts)


def test_ambiguous_is_not_attributed(agent):
    p = agent.lookup("Distribuidora Omega S.A.")
    assert p.entity.status.value == "AMBIGUOUS"
    assert p.portfolio is None
    assert p.recommendation.action == A.REFER_UNDERWRITER
    assert len([c for c in p.entity.candidates if c.accepted]) > 1


def test_web_failure_degrades_gracefully(settings):
    from src.agent.orchestrator import UnderwritingAgent
    from src.tools.cache import NullCache
    from src.tools.web_search import SearchError

    class Broken:
        name, cost_per_query = "broken", 0.0

        def search(self, q, n):
            raise SearchError("boom")

    p = UnderwritingAgent(settings, search=Broken(), cache=NullCache()).lookup("Cemex")
    assert p.web.error and "boom" in p.web.error
    assert any(m.field == "web" for m in p.missing_information)
    assert p.confidence.components["external_corroboration"] == 0.0


async def test_batch_isolates_failures(agent):
    res = await agent.batch([{"name": "PEMEX"}, {"name": "Volaris"}, {"name": ""}], concurrency=2)
    assert len(res) == 3
