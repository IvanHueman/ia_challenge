from datetime import date

from src.agent.conflicts import watchlist_conflicts
from src.schemas.models import WatchlistFlag


def _f(**kw):
    base = dict(watchlist_id="WL-X", client_id="C", client_name="x", flag_type="litigio_activo", severity="medio",
                status="resuelto", flag_date=date(2021, 1, 1), resolved_date=date(2022, 1, 1), notes="",
                match_basis="client_id", binding=True)
    base.update(kw)
    return WatchlistFlag(**base)


def test_notes_after_resolution():
    c = watchlist_conflicts([_f(notes="Demanda resuelta en 2023. Sin impacto activo.")], date(2026, 12, 2), set())
    assert len(c) == 1 and c[0].authority_winner == "unresolved" and "2023" in c[0].external_claim


def test_resolved_but_ongoing_notes():
    c = watchlist_conflicts([_f(notes="Demanda civil/mercantil en curso.")], date(2026, 12, 2), set())
    assert any(x.field.endswith(".status") for x in c)


def test_future_resolution_date():
    c = watchlist_conflicts([_f(resolved_date=date(2027, 1, 1))], date(2026, 12, 2), set())
    assert any("after as-of" in x.external_claim for x in c)


def test_non_binding_flags_ignored():
    assert watchlist_conflicts([_f(binding=False, notes="en curso")], date(2026, 12, 2), set()) == []


def test_orphan_id_conflict_surfaces():
    c = watchlist_conflicts([_f(status="activo", resolved_date=None, match_basis="name_alias_orphan_id")],
                            date(2026, 12, 2), {"REAL1"})
    assert c[0].authority_winner == "internal" and "REAL1" in c[0].external_claim
