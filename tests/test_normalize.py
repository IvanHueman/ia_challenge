import pytest

from src.resolution.normalize import is_acronym_of, legal_form, normalize_name


@pytest.mark.parametrize("raw", [
    "Tecnologías Bajío S.A. de C.V.", "TECNOLOGÍAS BAJÍO S.A. DE C.V.", "Tecnologias Bajio S.A. de C.V.",
    "Tecnologías Bajío SA de CV", "Tecnologías Bajío S.A. de C.V", "Tecnologías Bajío SACV",
])
def test_variants_collapse(raw):
    assert normalize_name(raw) == "tecnologias bajio"


def test_suffixes():
    assert normalize_name("Agroindustrias Mexica S. de R.L. de C.V.") == "agroindustrias mexica"
    assert normalize_name("Deacero S.A.P.I. de C.V.") == "deacero"
    assert normalize_name("Banco Azteca S.A. Institución de Banca Múltiple") == "banco azteca"
    assert normalize_name("Coca-Cola FEMSA S.A.B. de C.V.") == "coca cola femsa"
    assert normalize_name("SA") == "sa"  # never normalize to empty
    assert normalize_name(None) == ""


def test_acronyms():
    assert is_acronym_of("pemex", "petroleos mexicanos")
    assert is_acronym_of("cfe", "comision federal de electricidad")
    assert not is_acronym_of("bital", "grupo bital")
    assert not is_acronym_of("pemex", "pemex")


def test_legal_form_families():
    assert legal_form("COPPEL SA") == legal_form("Coppel S.A. de C.V.") == "sa"
    assert legal_form("Deacero S.A.P.I.") == legal_form("DEACERO SAPI") == "sapi"
    assert legal_form("Beta S.C") == "sc"
    assert legal_form("Bimbo") is None
