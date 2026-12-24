"""Chaque sous-règle du panneau porte un code stable, écrit au journal des corrections
(B13 de la revue du 2026-12-22)."""

import ast
import importlib.util
import json
import re
from collections import Counter
from pathlib import Path

from sqlalchemy import text

from src.models import Artist
from src.services.panneau.correcteurs import moteur
from src.services.panneau.modele import Arbitrage, Cas

RACINE = Path(__file__).resolve().parent.parent
REGLES = RACINE / "src" / "services" / "panneau" / "regles"


def _script():
    spec = importlib.util.spec_from_file_location(
        "usages_des_regles", RACINE / "scripts" / "usages_des_regles.py"
    )
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _arbitrages():
    for fichier in sorted(REGLES.glob("*.py")):
        for n in ast.walk(ast.parse(fichier.read_text(encoding="utf-8"))):
            if (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id == "Arbitrage"
            ):
                yield f"{fichier.name}:{n.lineno}", {k.arg: k.value for k in n.keywords}


def test_chaque_arbitrage_porte_un_code_litteral():
    fautifs = [
        ou
        for ou, mots in _arbitrages()
        if not isinstance(mots.get("regle"), ast.Constant)
        or not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", str(mots["regle"].value))
    ]
    assert not fautifs, f'`regle="famille.sous_regle"` manquant ou calculé : {fautifs}'


def test_un_code_designe_une_seule_sous_regle():
    comptes = Counter(mots["regle"].value for _, mots in _arbitrages())
    assert not [c for c, n in comptes.items() if n > 1]
    # Le script de comptes lit les mêmes.
    assert Counter(_script().codes_du_code()) == comptes


def test_le_journal_dit_quelle_sous_regle_a_tranche(data_manager, monkeypatch):
    artiste = Artist(name="Dicidens")
    artiste.id = data_manager.save_artist(artiste)
    cas = Cas("deezer_absent", None, "Interlude", "motif", cle="artiste|Interlude|1")
    tours = iter([[(cas, Arbitrage("s", "normal", "r", regle="deezer.solo_d_un_membre"))], []])
    monkeypatch.setattr(moteur, "charger_contexte", lambda dm, a: None)
    monkeypatch.setattr(moteur, "analyser", lambda dm, a, ctx: None)
    monkeypatch.setattr(moteur, "a_corriger", lambda *a: next(tours))
    bilan = moteur.corriger(data_manager, artiste)
    assert len(bilan.appliquees) == 1 and not bilan.echecs
    with data_manager.engine.connect() as conn:
        (brut,) = conn.execute(text("SELECT annulation FROM revue_corrections")).scalars()
        appliquees, defaites, sans_code, _ = _script().usages(conn)
    assert json.loads(brut)["regle"] == "deezer.solo_d_un_membre"
    assert appliquees == {"deezer.solo_d_un_membre": 1} and not any(defaites.values())
    assert sans_code == 0
