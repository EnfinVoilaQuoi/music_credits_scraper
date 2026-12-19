"""Après une fusion de graphies, l'héritage se recalcule (2026-12-18).

`fondre_graphies_credits.py` a fondu « Marlex (2) » dans « Marlex » sur les
ORIGINAUX ; les copies héritées gardaient « Marlex (2) », sans source : 14 fiches
en erreur `heritage_sans_source` à l'audit suivant. Tout script qui fond, renomme
ou retire des graphies de crédits recalcule donc l'héritage après avoir écrit.
"""

from __future__ import annotations

import ast
from pathlib import Path

from src.services import heritage_perime
from tests.test_heritage_recalcule import (
    _artiste,
    _credits,
    _l_original_perd,
    _original,
    _repasser,
    _version,
)

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
# Écrivains de crédits par graphie : qui les appelle recalcule l'héritage.
_ECRIVAINS_DE_GRAPHIES = {"fondre_graphies_credits"}


def _appels(arbre) -> set[str]:
    return {
        n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
        for n in ast.walk(arbre)
        if isinstance(n, ast.Call)
    }


def test_tout_script_de_graphies_recalcule_l_heritage():
    fautifs = []
    for chemin in sorted(_SCRIPTS.glob("*.py")):
        appels = _appels(ast.parse(chemin.read_text(encoding="utf-8")))
        ecrit = appels & _ECRIVAINS_DE_GRAPHIES or (
            "graphie" in chemin.stem and "forget_credit" in appels
        )
        if ecrit and "retirer_heritages_perimes" not in appels:
            fautifs.append(chemin.name)
    assert fautifs == [], f"fusion de graphies sans recalcul de l'héritage : {fautifs}"


def test_le_crible_voit_les_trois_scripts():
    vus = {
        c.name
        for c in _SCRIPTS.glob("*.py")
        if "retirer_heritages_perimes" in _appels(ast.parse(c.read_text(encoding="utf-8")))
    }
    assert {
        "fondre_graphies_credits.py",
        "appliquer_graphies_personnes.py",
        "fondre_deux_graphies.py",
    } <= vus


def test_le_recalcul_retire_la_copie_heritee_que_l_original_n_a_plus(data_manager):
    a = _artiste(data_manager, "Freeze Corleone")
    o = _original(data_manager, a, ["Marlex", "Marlex Bis"])
    v = _version(data_manager, a)
    _repasser(data_manager, a)
    _l_original_perd(data_manager, o, {"Marlex"})

    assert heritage_perime.retirer_heritages_perimes(data_manager) == 1
    assert _credits(data_manager, v.id) == {("Marlex", "Producer", "heritage")}
    assert heritage_perime.retirer_heritages_perimes(data_manager) == 0
