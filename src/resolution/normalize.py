"""Company-name normalization.

The same client appears as e.g. ``Tecnologías Bajío S.A. de C.V.``,
``TECNOLOGÍAS BAJÍO S.A. DE C.V.``, ``Tecnologias Bajio SA de CV`` and
``Tecnologías Bajío SACV``.  All of them must collapse to ``tecnologias bajio``.

Order matters:
1. lowercase + strip accents (NFKD, drop combining marks)
2. drop punctuation so ``S.A. de C.V.`` becomes ``sa de cv``
3. strip trailing Mexican legal-form suffixes, repeatedly
   (``... sa de cv`` -> ``...``; ``... sapi`` -> ``...``)
"""
from __future__ import annotations

import re
import unicodedata

# Longest forms first. Matched only at the END of the name, repeatedly, so that
# "Grupo SA Industrial" keeps its inner "sa" but "Foo SA de CV" loses the suffix.
_LEGAL_SUFFIXES = [
    r"institucion de banca multiple",
    r"s de rl de cv", r"s de r l de cv", r"srl de cv",
    r"sapi de cv", r"sab de cv", r"sa de cv", r"sc de rl", r"s en c",
    r"s de rl", r"s de r l",
    r"sacv", r"sapi", r"sab", r"srl", r"sc", r"sa", r"de cv", r"cv",
]
_SUFFIX_RE = re.compile(r"(?:\s+|^)(?:" + "|".join(_LEGAL_SUFFIXES) + r")$")
_NON_ALNUM = re.compile(r"[^a-z0-9\s]")
_SPACES = re.compile(r"\s+")


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def normalize_name(name: str | None) -> str:
    """Canonical comparison key for a company name. Returns '' for empty input."""
    if not name:
        return ""
    s = strip_accents(name).lower().replace("&", " y ")
    # "s.a." -> "sa", "c.v." -> "cv": remove dots *inside* tokens first, then other punctuation
    s = s.replace(".", "")
    s = _NON_ALNUM.sub(" ", s)
    s = _SPACES.sub(" ", s).strip()
    prev = None
    while prev != s:  # strip stacked suffixes, e.g. "sapi de cv" then nothing
        prev = s
        stripped = _SUFFIX_RE.sub("", s).strip()
        # never strip a name down to nothing ("SA" alone stays "sa")
        s = stripped or s
    return s


def is_acronym_of(query_norm: str, candidate_norm: str) -> bool:
    """True if ``query_norm`` can be built from word prefixes of ``candidate_norm``.

    Covers initialisms ("cfe" <- "comision federal de electricidad", stop-words
    may be skipped) and syllabic acronyms ("pemex" <- "petroleos mexicanos").
    Only meaningful for single-token queries, which is how acronyms are typed.
    """
    if " " in query_norm or len(query_norm) < 2:
        return False
    words = candidate_norm.split()
    if len(words) < 2:
        return False
    stop = {"de", "del", "la", "las", "los", "y", "el"}

    def rec(q: str, i: int) -> bool:
        if not q:
            return True
        if i >= len(words):
            return False
        w = words[i]
        # option: skip a stop-word
        if w in stop and rec(q, i + 1):
            return True
        # option: consume a prefix of length k of this word (k >= 1)
        for k in range(min(len(w), len(q)), 0, -1):
            if w[:k] == q[:k] and rec(q[k:], i + 1):
                return True
        return False

    # Every non-stop word must contribute; require at least 2 contributing words.
    return rec(query_norm, 0) and len([w for w in words if w not in stop]) >= 2


# Canonical legal forms. Different legal forms are different legal entities
# ("Transportes Castillo S.C." vs "Transportes Castillo S.A.P.I. de C.V."), but
# the data also truncates forms of the SAME entity ("COPPEL SA" vs "Coppel S.A.
# de C.V.", "Deacero S.A.P.I." vs "Deacero S.A.P.I. de C.V."), so compatibility
# is "same base form" (sa / sapi / sab / srl / sc), ignoring the "de C.V." tail.
_FORM_PATTERNS = [
    ("srl", r"(s de r ?l( de cv)?|srl( de cv)?)$"),
    ("sapi", r"sapi( de cv)?$"),
    ("sab", r"sab( de cv)?$"),
    ("sa", r"(sa de cv|sacv|sa)$"),
    ("sc", r"sc$"),
]


def legal_form(name: str | None) -> str | None:
    """Base legal form of a raw company name, or None if it has no suffix."""
    if not name:
        return None
    s = _SPACES.sub(" ", _NON_ALNUM.sub(" ", strip_accents(name).lower().replace(".", ""))).strip()
    s = re.sub(r"\s*institucion de banca multiple$", "", s)
    for form, pat in _FORM_PATTERNS:
        if re.search(r"(?:^|\s)" + pat, s):
            return form
    return None
