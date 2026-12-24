"""Tout ce qu'un correcteur du panneau écrit au journal sait se défaire.

`retablir` était une seule fonction de vingt branches ; un type d'annulation neuf
sans la sienne ne se serait vu qu'au premier « ↩ Rétablir » (2026-12-24).
"""

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.services import revue_auto

CORRECTEURS = Path(__file__).parents[1] / "src" / "services" / "panneau" / "correcteurs"


def _types_ecrits() -> set[str]:
    """Les `{"type": "…"}` écrits en dur par les correcteurs."""
    return {
        v.value
        for fichier in CORRECTEURS.glob("*.py")
        for n in ast.walk(ast.parse(fichier.read_text(encoding="utf-8")))
        if isinstance(n, ast.Dict)
        for c, v in zip(n.keys, n.values, strict=True)
        if isinstance(c, ast.Constant) and c.value == "type" and isinstance(v, ast.Constant)
    }


def test_chaque_geste_a_son_annulation():
    assert _types_ecrits() == set(revue_auto.ANNULATIONS)


def _correction(nature):
    return {"id": 1, "track_id": 7, "annulation": {"type": nature}}


def test_un_type_inconnu_leve_sans_rien_ecrire():
    """`dm=None` : la moindre écriture lèverait autre chose."""
    artiste = SimpleNamespace(tracks=[SimpleNamespace(id=7)])
    with pytest.raises(ValueError, match="type inconnu"):
        revue_auto.retablir(None, artiste, _correction("neuf"))


def test_sans_sa_fiche_un_geste_de_fiche_leve():
    with pytest.raises(LookupError, match="plus dans la discographie"):
        revue_auto.retablir(None, SimpleNamespace(tracks=[]), _correction("lrc"))
