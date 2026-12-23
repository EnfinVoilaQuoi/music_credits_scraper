"""Le panneau « À trancher » (`src/services/panneau/`) tient sa forme.

`politiques_revue.py`, `revue.py` et `revue_auto.py` faisaient 11 800 lignes (§6 de
la revue du 2026-12-22) : trois étages depuis (détecteurs, règles, correcteurs), une
famille par fichier. Les trois anciens noms n'en sont plus que les façades.
"""

import ast
import importlib
import re
from pathlib import Path

import pytest

RACINE = Path(__file__).parents[1]
PAQUET = RACINE / "src" / "services" / "panneau"
#: Un étage ne lit que lui-même, les précédents et `modele`.
ETAGES = ("detecteurs", "regles", "correcteurs")
FACADES = {"detecteurs": "revue", "regles": "politiques_revue", "correcteurs": "revue_auto"}
MODULES = {
    p.relative_to(PAQUET).with_suffix("").as_posix().replace("/", "."): p
    for p in PAQUET.rglob("*.py")
    if p.stem != "__init__"
}

#: Au-delà, une famille se recoupe (la plus grosse, `regles.spotify`, en a 675).
LIGNES_MAX = 900


def _source(chemin: Path) -> str:
    return chemin.read_text(encoding="utf-8")


def _importes(chemin: Path) -> set[str]:
    """Les modules que celui-ci importe, où que ce soit (`from a import b` : `a.b`
    aussi)."""
    vus = set()
    for n in ast.walk(ast.parse(_source(chemin))):
        if isinstance(n, ast.ImportFrom) and n.module:
            vus |= {n.module, *(f"{n.module}.{a.name}" for a in n.names)}
        elif isinstance(n, ast.Import):
            vus |= {a.name for a in n.names}
    return vus


def _voisins(chemin: Path) -> set[str]:
    prefixe = "src.services.panneau."
    return {m.removeprefix(prefixe) for m in _importes(chemin)} & MODULES.keys()


def _publics(chemin: Path) -> set[str]:
    noms = set()
    for n in ast.parse(_source(chemin)).body:
        if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
            noms.add(n.name)
        elif isinstance(n, ast.Assign):
            noms |= {c.id for t in n.targets for c in ast.walk(t) if isinstance(c, ast.Name)}
        elif isinstance(n, ast.AnnAssign):
            noms.add(n.target.id)
    return {n for n in noms if not n.startswith("_")}


def test_aucune_famille_ne_regrossit():
    trop = {m: n for m, p in MODULES.items() if (n := len(_source(p).splitlines())) > LIGNES_MAX}
    assert not trop


def test_les_familles_ne_font_pas_de_cycle():
    reste = {m: _voisins(p) for m, p in MODULES.items()}
    while pretes := {m for m, v in reste.items() if not v & reste.keys()}:
        reste = {m: v for m, v in reste.items() if m not in pretes}
    assert not reste


def test_un_etage_ne_lit_pas_le_suivant():
    fautifs = {
        (m, v)
        for m, p in MODULES.items()
        for v in _voisins(p)
        if v != "modele"
        and (m == "modele" or ETAGES.index(v.split(".")[0]) > ETAGES.index(m.split(".")[0]))
    }
    assert not fautifs


def test_une_famille_n_importe_pas_une_facade():
    """Une exception : `cas_par_regle` lit les juges par `politiques_revue`."""
    facades = {f"src.services.{f}" for f in FACADES.values()}
    fautifs = {(m, f) for m, p in MODULES.items() for f in _importes(p) & facades}
    assert fautifs == {("correcteurs.moteur", "src.services.politiques_revue")}


@pytest.mark.parametrize("etage", ETAGES)
def test_la_facade_rend_chaque_nom_public(etage):
    """Un nom oublié ne se verrait qu'au premier script qui l'appelle."""
    facade = importlib.import_module(f"src.services.{FACADES[etage]}")
    publics = {n for m, p in MODULES.items() if m.startswith(etage) for n in _publics(p)}
    assert publics
    # Lu et rendu par la façade des règles jusqu'au 2026-12-23.
    ailleurs = {"FAMILLES_SANS_LE_CLIP", "versions_de_la_page_principale"}
    assert publics - set(facade.__all__) - ailleurs == set()


def test_aucun_reglage_ne_se_pose_sur_une_facade():
    """`revue.X = …` ne change que la façade : le module garde sa valeur, et une
    simulation mesurerait la même chose deux fois."""
    noms = "|".join(["pol", "au", "audit", "audit_mod", *FACADES.values()])
    pose = re.compile(rf"^\s*(?:{noms})\.[A-Z_]+\s*=[^=]", re.M)
    patch = re.compile(rf"setattr\(\s*(?:{noms}),\s*\"([A-Z_]+)\"")
    fautifs = [
        p.name
        for dossier in ("src", "scripts", "tests")
        for p in (RACINE / dossier).rglob("*.py")
        if p.name != Path(__file__).name and (pose.search(_source(p)) or patch.search(_source(p)))
    ]
    assert not fautifs
