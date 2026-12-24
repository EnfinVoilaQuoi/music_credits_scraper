"""Un écart de durée a un nom, et ce nom une seule valeur (B12, revue du 2026-12-22)."""

import ast
import re
from pathlib import Path

from src.services.regles import PORTIERS
from src.utils import seuils_durees as sd

SRC = Path(__file__).resolve().parent.parent / "src"

#: Des noms qui ont valu 2 ou 5 selon le module : ils ne reviennent pas.
AMBIGUS = {"TOLERANCE", "TOLERANCE_S", "TOLERANCE_DUREE", "TOLERANCE_DUREE_S", "ECART_DUREE_S"}
VALEURS = {2, 5, 10}


def _modules():
    for fichier in sorted(SRC.rglob("*.py")):
        if fichier.name != "seuils_durees.py":
            yield fichier.relative_to(SRC).as_posix(), ast.parse(fichier.read_text("utf-8"))


def test_les_trois_valeurs():
    """Changer l'une d'elles change une vingtaine de règles : simuler d'abord."""
    assert (sd.MEME_FICHIER_S, sd.MEME_ENREGISTREMENT_S, sd.AUTRE_VERSION_S) == (2, 5, 10)


def test_aucun_nom_ambigu_n_est_redefini():
    fautifs = [
        f"{module}:{n.lineno} {c.id}"
        for module, arbre in _modules()
        for n in arbre.body
        if isinstance(n, ast.Assign)
        for c in n.targets
        if isinstance(c, ast.Name) and c.id in AMBIGUS
    ]
    assert not fautifs, f"prendre un nom de `src/utils/seuils_durees.py` : {fautifs}"


def test_aucune_duree_ne_se_compare_a_un_nombre_nu():
    """`abs(a.duration - b.duration) <= 2` : lequel des trois ?"""
    fautifs = [
        f"{module}:{n.lineno} {ast.unparse(n)[:90]}"
        for module, arbre in _modules()
        for n in ast.walk(arbre)
        if isinstance(n, ast.Compare)
        and isinstance(n.left, ast.Call)
        and ast.unparse(n.left.func) == "abs"
        and re.search(r"dur(ee|ation)", ast.unparse(n.left))
        and any(isinstance(c, ast.Constant) and c.value in VALEURS for c in n.comparators)
    ]
    assert not fautifs, f"prendre un nom de `src/utils/seuils_durees.py` : {fautifs}"


def test_les_portiers_voient_un_seuil_changer():
    """Une constante déplacée hors d'un module haché ferait un portier aveugle."""
    for portier in ("certifs", "recherche_youtube"):
        assert "src.utils.seuils_durees" in PORTIERS[portier]
