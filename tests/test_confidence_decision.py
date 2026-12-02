from datetime import date

from src.schemas.confidence import compute_confidence
from src.schemas.decision import decide
from src.schemas.models import (
    ClaimsSection, Conflict, EntityResolution, EntityStatus, PortfolioSection, RecommendedAction as A,
    WatchlistFlag, WatchlistSection, WebFinding, WebSection,
)


def _entity(status=EntityStatus.RESOLVED, score=100.0):
    return EntityResolution(query="x", normalized_query="x", status=status, match_score=score, match_method="exact_normalized")


def _pf(n=30, industry=True):
    return PortfolioSection(total_policies=n, active_policies=2, total_premium_mxn=1e6, active_premium_mxn=1e5,
                            total_sum_insured_mxn=1e7, active_sum_insured_mxn=1e6, first_policy_start=date(2021, 1, 1),
                            last_policy_end=date(2026, 1, 1), relationship_years=5, coverage_types={"Ingeniería": n},
                            declared_industries={"Manufactura": n} if industry else {}, industry_missing_pct=0,
                            locations=["A"], policies_by_year={})


def _cl(n=5, lr=0.5, disputed=0):
    return ClaimsSection(claim_count=n, open_claims=0, disputed_claims=disputed, closed_claims=n, total_incurred_mxn=lr * 1e6,
                         total_reserved_mxn=0, avg_claim_loss_ratio=lr, max_claim_loss_ratio=lr, portfolio_loss_ratio=lr,
                         claim_frequency=0.1, first_claim_date=None, last_claim_date=None, claim_types={})


WEB_OK = WebSection(depth="light", depth_reason="", findings=[
    WebFinding(query="q", title="t", url=f"u{i}", snippet="s", relevant=True, provider="f") for i in range(3)])


def _flag(sev, status="activo", ftype="investigacion_fraude", binding=True):
    return WatchlistFlag(watchlist_id="WL", client_id="C", client_name="x", flag_type=ftype, severity=sev, status=status,
                         flag_date=date(2022, 1, 1), notes="", match_basis="client_id", binding=binding)


def test_confidence_bounds_and_levels():
    hi = compute_confidence(_entity(), _pf(), _cl(), WatchlistSection(), WEB_OK, [])
    assert hi.level == "HIGH" and 0.75 <= hi.score <= 1
    lo = compute_confidence(_entity(EntityStatus.NOT_FOUND, 0), None, None, WatchlistSection(),
                            WebSection(depth="deep", depth_reason="", error="x"), [])
    assert lo.score == 0.0 and lo.level == "LOW"


def test_conflicts_penalize_monotonically():
    c = Conflict(field="f", internal_claim="a", external_claim="b", authority_winner="unresolved", reasoning="r", detected_by="rule")
    base = compute_confidence(_entity(), _pf(), _cl(), WatchlistSection(), WEB_OK, []).score
    one = compute_confidence(_entity(), _pf(), _cl(), WatchlistSection(), WEB_OK, [c]).score
    five = compute_confidence(_entity(), _pf(), _cl(), WatchlistSection(), WEB_OK, [c] * 5).score
    assert base > one > five and round(base - five, 3) == 0.20  # capped penalty


def test_missing_industry_lowers_confidence():
    a = compute_confidence(_entity(), _pf(industry=True), _cl(), WatchlistSection(), WEB_OK, []).score
    b = compute_confidence(_entity(), _pf(industry=False), _cl(), WatchlistSection(), WEB_OK, []).score
    assert a > b


def _decide(flags=(), cl=None, entity=None, conflicts=()):
    wl = WatchlistSection(flags=list(flags))
    conf = compute_confidence(entity or _entity(), _pf(), cl or _cl(), wl, WEB_OK, list(conflicts))
    return decide(entity or _entity(), wl, cl or _cl(), list(conflicts), conf, [])[0]


def test_decision_matrix():
    assert _decide() == A.APPROVE
    assert _decide([_flag("crítico")]) == A.DECLINE
    assert _decide([_flag("crítico", ftype="sancion_regulatoria")]) == A.ESCALATE_COMPLIANCE
    assert _decide([_flag("bajo", ftype="persona_politicamente_expuesta")]) == A.ESCALATE_COMPLIANCE
    assert _decide([_flag("alto", ftype="pago_incumplido")]) == A.REFER_UNDERWRITER
    assert _decide([_flag("medio", ftype="litigio_activo")]) == A.APPROVE_WITH_CONDITIONS
    assert _decide([_flag("alto", status="resuelto")]) == A.APPROVE_WITH_CONDITIONS
    assert _decide(cl=_cl(lr=1.3)) == A.REFER_UNDERWRITER
    assert _decide(cl=_cl(lr=0.8)) == A.APPROVE_WITH_CONDITIONS
    # non-binding (homonym) critical flag never declines, only refers
    assert _decide([_flag("crítico", binding=False)]) == A.REFER_UNDERWRITER
