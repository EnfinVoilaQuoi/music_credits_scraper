"""Une décision sur un cas sans fiche tient quand la source change un détail
(e75, 2026-12-22)."""

import importlib.util
import json
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import text

from src.services import revue
from src.services.revue_auto import preuves_de_la_correction

_CHEMIN = Path(__file__).parents[1] / "alembic" / "versions" / "e75_cles_de_cas_stables.py"
_spec = importlib.util.spec_from_file_location("e75", _CHEMIN)
e75 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(e75)


def _preuves(nom: str) -> dict:
    return {
        "piste_deezer": 85508146,
        "ecart": {"album": {"contributors": [[1057597, nom]]}},
        "empreinte": "apparition:85508146",
    }


def _ancienne(titre: str, preuves: dict) -> str:
    return f"artiste|{titre}|" + json.dumps(preuves, sort_keys=True)


def test_la_cle_ne_suit_que_l_empreinte():
    """Deezer a changé « Schoolboy Q » en « ScHoolboy Q » sur *Black Hippy 2*."""
    a, b = (
        revue.cas_de_run("deezer_apparition", None, "The Heart Pt3", "m", _preuves(n))
        for n in ("Schoolboy Q", "ScHoolboy Q")
    )
    assert a.cle == b.cle == "artiste|apparition:85508146"
    assert e75.cle_stable(_ancienne("The Heart Pt3", _preuves("Schoolboy Q"))) == a.cle


@pytest.mark.parametrize(
    "cle",
    [
        "g93763|link_candidate:1",
        "artiste|sniper",
        "artiste|Titre|{illisible",
        'artiste|Titre|{"musicbrainz": 1}',
        "artiste|apparition:85508146",
    ],
)
def test_une_autre_cle_ne_se_convertit_pas(cle):
    assert e75.cle_stable(cle) is None


def test_deux_decisions_qui_se_rejoignent_gardent_celle_de_l_humain(data_manager):
    with data_manager.engine.begin() as conn:
        conn.execute(text("INSERT INTO artists (id, name) VALUES (1, 'ScHoolboy Q')"))
        for i, nom, note, jour in (
            (1, "Schoolboy Q", "décision utilisateur", "2026-11-01"),
            (2, "ScHoolboy Q", "regle:deezer", "2026-12-01"),
        ):
            for table, colonnes, valeurs in (
                ("revue_verdicts", "verdict, note, decided_at", "'normal', :n, :j"),
                ("revue_corrections", "action, applied_at", "'x', :j"),
            ):
                conn.execute(
                    text(
                        f"INSERT INTO {table} (id, artist_id, detecteur, cle, {colonnes}) "
                        f"VALUES (:i, 1, 'deezer_apparition', :c, {valeurs})"
                    ),
                    {"i": i, "c": _ancienne("The Heart Pt3", _preuves(nom)), "n": note, "j": jour},
                )
        ordre = "COALESCE(note, '') LIKE 'regle:%', decided_at DESC, id DESC"
        for _ in range(2):  # rejouée, elle ne change plus rien
            e75._convertir(conn, "revue_verdicts", ordre, unique=True)
            e75._ranger_les_preuves(conn)
            e75._convertir(conn, "revue_corrections", "id", unique=False)
    with closing(data_manager.engine.connect()) as conn:
        assert conn.execute(text("SELECT id, cle FROM revue_verdicts")).all() == [
            (1, "artiste|apparition:85508146")
        ]
    corrections = data_manager.corrections_revue(1)
    assert [preuves_de_la_correction(c) for c in corrections] == [
        _preuves("ScHoolboy Q"),
        _preuves("Schoolboy Q"),
    ]
