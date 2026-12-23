"""L'audit des données (`src/services/familles_audit/`) tient sa forme.

`audit.py` faisait 3 960 lignes (§6 de la revue du 2026-12-22) : un fichier par
sujet depuis, et `services.audit` n'en est plus que la façade.
"""

import ast
import re
from pathlib import Path

from src.services import audit

PAQUET = Path(__file__).parents[1] / "src" / "services" / "familles_audit"
MODULES = {p.stem: p.read_text(encoding="utf-8") for p in PAQUET.glob("*.py")}
del MODULES["__init__"]
LIGNES_MAX = 900


def test_aucune_famille_ne_regrossit():
    assert {m: n for m, s in MODULES.items() if (n := len(s.splitlines())) > LIGNES_MAX} == {}


def test_les_familles_ne_font_pas_de_cycle():
    motif = re.compile(r"^\s*from src\.services\.familles_audit\.(\w+) import", re.M)
    reste = {m: set(motif.findall(s)) for m, s in MODULES.items()}
    while pretes := {m for m, v in reste.items() if not v & reste.keys()}:
        reste = {m: v for m, v in reste.items() if m not in pretes}
    assert not reste


def test_la_facade_rend_chaque_nom_public():
    publics = set()
    for source in MODULES.values():
        for n in ast.parse(source).body:
            if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
                publics.add(n.name)
            elif isinstance(n, ast.Assign):
                publics |= {c.id for t in n.targets for c in ast.walk(t) if isinstance(c, ast.Name)}
            elif isinstance(n, ast.AnnAssign):
                publics.add(n.target.id)
    publics = {n for n in publics if not n.startswith("_")}
    assert len(publics) > 90
    # Un réglage lu par la façade rendrait le VRAI dossier à un test.
    assert publics - set(audit.__all__) == {"DOSSIER_IMAGES"}
