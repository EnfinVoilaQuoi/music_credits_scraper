"""Le paquet des règles du panneau (`src/services/panneau/`) tient sa forme.

`politiques_revue.py` faisait 5 288 lignes (§6 de la revue du 2026-12-22) : une
famille par fichier depuis, et `politiques_revue` n'en est plus que la façade.
"""

import ast
import re
from pathlib import Path

from src.services import politiques_revue

RACINE = Path(__file__).parents[1]
PAQUET = RACINE / "src" / "services" / "panneau"
MODULES = {p.stem: p for p in PAQUET.glob("*.py") if p.stem != "__init__"}

#: Au-delà, une famille se recoupe (la plus grosse, `spotify`, en a 677).
LIGNES_MAX = 900


def _source(chemin: Path) -> str:
    return chemin.read_text(encoding="utf-8")


def _voisins(chemin: Path) -> set[str]:
    """Les modules du paquet que celui-ci importe, où que ce soit."""
    return set(re.findall(r"^\s*from src\.services\.panneau\.(\w+) import", _source(chemin), re.M))


def test_aucune_famille_ne_regrossit():
    trop = {m: n for m, p in MODULES.items() if (n := len(_source(p).splitlines())) > LIGNES_MAX}
    assert not trop


def test_les_familles_ne_font_pas_de_cycle():
    reste = {m: _voisins(p) for m, p in MODULES.items()}
    while pretes := {m for m, v in reste.items() if not v & reste.keys()}:
        reste = {m: v for m, v in reste.items() if m not in pretes}
    assert not reste


def test_une_famille_n_importe_ni_la_facade_ni_le_correcteur():
    fautifs = {
        m
        for m, p in MODULES.items()
        if re.search(
            r"import .*politiques_revue|politiques_revue import|revue_auto import", _source(p)
        )
    }
    assert not fautifs


def test_la_facade_rend_chaque_nom_public():
    """Un nom oublié ne se verrait qu'au premier script qui l'appelle."""
    publics = set()
    for p in MODULES.values():
        for n in ast.parse(_source(p)).body:
            if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
                publics.add(n.name)
            elif isinstance(n, ast.Assign):
                publics |= {c.id for c in n.targets if isinstance(c, ast.Name)}
            elif isinstance(n, ast.AnnAssign):
                publics.add(n.target.id)
    publics = {n for n in publics if not n.startswith("_")}
    assert publics
    assert publics - set(politiques_revue.__all__) == set()


def test_aucun_reglage_ne_se_pose_sur_la_facade():
    """`politiques_revue.X = …` ne change que la façade : la règle garde sa
    valeur, et une simulation mesurerait la même chose deux fois."""
    pose = re.compile(r"^\s*politiques_revue\.[A-Z_]+\s*=[^=]", re.M)
    patch = re.compile(r"setattr\(\s*(?:pol|politiques_revue),\s*\"([A-Z_]+)\"")
    fautifs = [
        p.name
        for dossier in ("src", "scripts", "tests")
        for p in (RACINE / dossier).rglob("*.py")
        if p.name != Path(__file__).name and (pose.search(_source(p)) or patch.search(_source(p)))
    ]
    assert not fautifs
