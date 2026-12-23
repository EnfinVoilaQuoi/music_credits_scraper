"""Le dépôt des morceaux (`src/utils/depot/`) tient sa forme.

`track_repository.py` faisait 10 171 lignes (§6 de la revue du 2026-12-22) : une
classe mixte par sujet depuis, réunies par `TrackRepository`.
"""

import ast
from collections import Counter

import pytest

from src.utils.track_repository import TrackRepository
from tests.aides_depot import fichiers_du_depot

#: Au-delà, un sujet se recoupe (le plus gros, la fiche elle-même, en a ~1 040).
LIGNES_MAX = 1_200

MIXTES = TrackRepository.__bases__


def test_aucun_sujet_ne_regrossit():
    trop = {
        f.name: n
        for f in fichiers_du_depot()
        if (n := len(f.read_text(encoding="utf-8").splitlines())) > LIGNES_MAX
    }
    assert not trop


def test_un_nom_n_est_defini_que_dans_une_classe():
    """L'ordre d'héritage masquerait le second, sans une erreur."""
    compte = Counter(
        nom for c in (TrackRepository, *MIXTES) for nom in vars(c) if not nom.startswith("__")
    )
    assert len(compte) > 255
    assert [nom for nom, n in compte.items() if n > 1] == []


def test_chaque_classe_du_dossier_est_reunie():
    """Une classe mixte oubliée ne manquerait qu'à son premier appelant."""
    ecrites = {
        n.name
        for f in fichiers_du_depot()
        for n in ast.parse(f.read_text(encoding="utf-8")).body
        if isinstance(n, ast.ClassDef) and n.name.startswith("Depot")
    }
    assert ecrites == {c.__name__ for c in MIXTES}


@pytest.mark.parametrize("fichier", fichiers_du_depot()[1:], ids=lambda f: f.stem)
def test_une_classe_mixte_ne_lit_que_le_commun(fichier):
    """Elles s'appellent par `self` : un import de l'une à l'autre ferait un cycle."""
    importes = {
        n.module
        for n in ast.walk(ast.parse(fichier.read_text(encoding="utf-8")))
        if isinstance(n, ast.ImportFrom) and n.module
    }
    interdits = {
        m
        for m in importes
        if m == "src.utils.track_repository"
        or (m.startswith("src.utils.depot.") and m != "src.utils.depot.commun")
    }
    assert not interdits
