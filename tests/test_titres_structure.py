"""Le juge des titres (`src/utils/titres/`) tient sa forme.

`version_descriptors.py` faisait 2 960 lignes (§6 de la revue du 2026-12-22) : un
sujet par fichier depuis, et l'ancien nom n'en est plus que la façade.
"""

import ast
import re
from pathlib import Path

from src.services import regles
from src.utils import version_descriptors

PAQUET = Path(__file__).parents[1] / "src" / "utils" / "titres"
MODULES = {p.stem: p.read_text(encoding="utf-8") for p in PAQUET.glob("*.py")}
del MODULES["__init__"]
LIGNES_MAX = 900


def test_aucun_sujet_ne_regrossit():
    assert {m: n for m, s in MODULES.items() if (n := len(s.splitlines())) > LIGNES_MAX} == {}


def test_les_sujets_ne_font_pas_de_cycle():
    motif = re.compile(r"^\s*from src\.utils\.titres\.(\w+) import", re.M)
    reste = {m: set(motif.findall(s)) for m, s in MODULES.items()}
    while pretes := {m for m, v in reste.items() if not v & reste.keys()}:
        reste = {m: v for m, v in reste.items() if m not in pretes}
    assert not reste


def test_un_sujet_n_importe_pas_la_facade():
    assert [m for m, s in MODULES.items() if "version_descriptors import" in s] == []


def test_la_facade_rend_chaque_nom_public():
    publics = set()
    for source in MODULES.values():
        for n in ast.parse(source).body:
            if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
                publics.add(n.name)
            elif isinstance(n, ast.Assign):
                publics |= {c.id for t in n.targets for c in ast.walk(t) if isinstance(c, ast.Name)}
    publics = {n for n in publics if not n.startswith("_")}
    assert len(publics) > 90
    assert publics - set(version_descriptors.__all__) == set()


def test_les_portiers_suivent_chaque_module():
    """Un module oublié : sa règle changerait sans qu'aucun artiste soit rejoué."""
    attendus = {f"src.utils.titres.{m}" for m in MODULES}
    assert set(regles.JUGE_DES_TITRES) == attendus
    for portier in ("certifs", "recherche_youtube"):
        assert attendus <= set(regles.PORTIERS[portier]), portier
    assert not any("src.utils.version_descriptors" in e for e in regles.PORTIERS.values())
