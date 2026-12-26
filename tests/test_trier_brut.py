"""Le tri du brut (décision utilisateur 2026-12-26) : suppression définitive, donc rien
sans une copie complète du brut d'aujourd'hui."""

import importlib.util
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from src.persistence import brut

_CHEMIN = Path(__file__).resolve().parent.parent / "scripts" / "trier_brut.py"
_spec = importlib.util.spec_from_file_location("trier_brut", _CHEMIN)
trier = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(trier)

NEXT = "https://music.youtube.com/youtubei/v1/next?videoId=a"
ANCIENNE, RECENTE = trier.RECHERCHES_YTM + "query=a", trier.RECHERCHES_YTM + "query=b"


@pytest.fixture
def magasin():
    """Trois lectures d'une page, une recherche ancienne, une récente, une de Deezer."""
    brut.consigner("deezer", "https://api.deezer.com/track/1", 200, b"{}")  # crée la table
    brut.fermer()
    lignes = [
        ("ytmusic", NEXT, 900, "2026-11-01T00:00:00"),
        ("ytmusic", NEXT, 1000, "2026-12-01T00:00:00"),
        ("ytmusic", ANCIENNE, 500, "2020-01-01T00:00:00"),
        ("ytmusic", RECENTE, 500, "2999-01-01T00:00:00"),
    ]
    with closing(sqlite3.connect(brut.CHEMIN)) as c, c:
        c.executemany(
            "INSERT INTO brut (source, requete, statut, empreinte, corps, taille, "
            "premiere_lecture, derniere_lecture) VALUES (?1, ?2, 200, 'x', x'00', ?3, ?4, ?4)",
            lignes,
        )
    return brut.CHEMIN


def _gardees(chemin):
    with closing(sqlite3.connect(chemin)) as c:
        return [r[0] for r in c.execute("SELECT id FROM brut ORDER BY id")]


def _lancer(monkeypatch, *args):
    monkeypatch.setattr("sys.argv", ["trier_brut.py", *map(str, args)])
    return trier.main()


def test_a_blanc_ou_sans_copie_rien_ne_part(magasin, monkeypatch, tmp_path):
    avant = _gardees(magasin)
    assert _lancer(monkeypatch) == 0
    assert _lancer(monkeypatch, "--apply") == 1
    assert _lancer(monkeypatch, "--apply", "--copie", tmp_path / "absente.db") == 1
    assert _lancer(monkeypatch, "--apply", "--copie", magasin) == 1  # pas une copie
    copie = tmp_path / "copie.db"
    shutil.copy(magasin, copie)
    with closing(sqlite3.connect(magasin)) as c, c:  # une réponse lue depuis la copie
        c.execute(
            "INSERT INTO brut (source, requete, statut, empreinte, corps, taille, "
            "premiere_lecture, derniere_lecture) SELECT source, 'z', statut, empreinte, corps, "
            "taille, premiere_lecture, derniere_lecture FROM brut LIMIT 1"
        )
    assert _lancer(monkeypatch, "--apply", "--copie", copie) == 1
    assert _gardees(magasin)[:-1] == avant


def test_le_tri_garde_la_derniere_page_et_les_recherches_recentes(magasin, monkeypatch, tmp_path):
    copie = tmp_path / "copie.db"
    shutil.copy(magasin, copie)
    assert _lancer(monkeypatch, "--apply", "--copie", copie) == 0
    assert _gardees(magasin) == [1, 3, 5]
    assert _lancer(monkeypatch) == 0 and _gardees(copie) == [1, 2, 3, 4, 5]
