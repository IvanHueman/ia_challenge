"""Entity resolution against the real data (ground truth verified by hand)."""


def test_exact_variant_resolves(matcher):
    r = matcher.match("TECNOLOGIAS BAJIO SACV")
    # 5 legal entities are literally called "Tecnologías Bajío S.A. de C.V." -> must stay ambiguous
    assert r.status == "AMBIGUOUS" and "TRXC402501XTH" in r.accepted_ids


def test_state_hint_disambiguates_homonyms(matcher):
    r = matcher.match("Tecnologías Bajío S.A. de C.V.", state_hint="Tamaulipas")
    assert r.status == "RESOLVED" and r.accepted_ids == ["TRXC402501XTH"]


def test_legal_form_narrows(matcher):
    r = matcher.match("Transportes Castillo S.A.P.I. de C.V.", state_hint="Nuevo León")
    assert r.accepted_ids == ["EOPU956416RGW"]


def test_pemex_alias_merges_orphan_watchlist_id(matcher):
    r = matcher.match("PEMEX")
    assert r.status == "RESOLVED"
    assert set(r.accepted_ids) == {"FNRC712719PIK", "FAMS000002A1"}


def test_trade_name_variants(matcher):
    assert matcher.match("Volaris").accepted_ids == ["GLHZ273676BKQ"]
    assert matcher.match("Aeromexico").accepted_ids == ["XVPV231412HB3"]
    assert matcher.match("Grupo Bimbo").accepted_ids == matcher.match("BIMBO S.A. de C.V.").accepted_ids


def test_typo_tolerance(matcher):
    r = matcher.match("Deaccero")
    assert "FBJE38215005G" in r.accepted_ids


def test_femsa_vs_coca_cola_femsa_kept_apart(matcher):
    assert matcher.match("FEMSA").accepted_ids != matcher.match("Coca-Cola FEMSA").accepted_ids


def test_generic_token_guard(matcher):
    # shares only the generic word "Transportes" with hundreds of names
    r = matcher.match("Transportes Zzyzx")
    assert r.status == "NOT_FOUND"


def test_unknown_company(matcher):
    assert matcher.match("Acme Widgets International").status == "NOT_FOUND"


def test_client_id_override(matcher):
    r = matcher.match("anything", client_id="FBJE38215005G")
    assert r.status == "RESOLVED" and r.method == "manual_client_id"
