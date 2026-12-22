"""Une fusion se défait depuis son journal, sans restaurer la base (2026-12-22)."""

import sqlite3
from contextlib import closing

import pytest
from sqlalchemy import text

from scripts import defaire_fusion
from src.models import Artist, Track
from src.utils import corrections_fiches
from src.utils import journal_fusions as jf


def _contenu(base) -> dict:
    """Toute la base, table par table (compteurs AUTOINCREMENT exceptés)."""
    with closing(sqlite3.connect(base)) as conn:
        return {
            t: conn.execute(f'SELECT rowid, * FROM "{t}" ORDER BY rowid').fetchall()
            for t in jf._tables(conn)
        }


@pytest.fixture
def fiches(data_manager):
    dm = data_manager
    a = Artist(name="Eminem")
    a.id = dm.save_artist(a)
    ids = []
    for titre, kw in (
        ("Solo", {"genius_id": 1, "youtube_url": "https://youtu.be/aaaaaaaaaaa"}),
        ("Solo (Audio)", {"deezer_id": 2, "youtube_url": "https://youtu.be/bbbbbbbbbbb"}),
    ):
        t = Track(title=titre, artist=a)
        for k, v in kw.items():
            setattr(t, k, v)
        ids.append(dm.save_track(t))
    with dm.engine.begin() as conn:
        for tid, nom in ((ids[0], "Dre"), (ids[1], "Dre"), (ids[1], "Mel-Man")):
            conn.execute(
                text("INSERT INTO credits (track_id, name, role) VALUES (:t, :n, 'Producer')"),
                {"t": tid, "n": nom},
            )
            conn.execute(
                text(
                    "INSERT OR REPLACE INTO observations (track_id, field, source, value) "
                    "VALUES (:t, 'duration', :s, '200')"
                ),
                {"t": tid, "s": "deezer" if nom == "Dre" else "youtube"},
            )
    return dm, *ids


def _journal(dm):
    (chemin,) = jf.dossier_du_journal(dm.db_path).iterdir()
    return chemin


def test_une_fusion_defaite_rend_la_base_a_l_identique(fiches):
    dm, gardee, absorbee = fiches
    avant = _contenu(dm.db_path)
    assert dm.merge_tracks(gardee, absorbee)
    assert _contenu(dm.db_path) != avant
    corrections_fiches.memoriser_fusion("Eminem", {"titre": "Solo (Audio)"}, {"genius_id": 1})
    chemin = _journal(dm)

    assert defaire_fusion.defaire(dm, chemin, apply=False, malgre_ecarts=False) == 0
    assert _contenu(dm.db_path) != avant  # à blanc
    assert defaire_fusion.defaire(dm, chemin, apply=True, malgre_ecarts=False) == 0
    assert _contenu(dm.db_path) == avant  # la consigne comprise


def test_ce_qui_a_change_depuis_se_montre_avant_d_etre_defait(fiches, capsys):
    dm, gardee, absorbee = fiches
    assert dm.merge_tracks(gardee, absorbee)
    with dm.engine.begin() as conn:
        conn.execute(text("UPDATE tracks SET album = 'Neuf' WHERE id = :t"), {"t": gardee})
    chemin = _journal(dm)

    assert defaire_fusion.defaire(dm, chemin, apply=True, malgre_ecarts=False) == 1
    assert f"changée depuis : tracks #{gardee}" in capsys.readouterr().out
    assert defaire_fusion.defaire(dm, chemin, apply=True, malgre_ecarts=True) == 0
    with dm.engine.connect() as conn:
        lues = dict(conn.execute(text("SELECT id, title FROM tracks")).fetchall())
        album = conn.execute(text("SELECT album FROM tracks WHERE id = :t"), {"t": gardee}).scalar()
        noms = conn.execute(
            text("SELECT name FROM credits WHERE track_id = :t ORDER BY name"), {"t": absorbee}
        ).scalars()
        assert lues == {gardee: "Solo", absorbee: "Solo (Audio)"}
        assert album == "Neuf"
        assert list(noms) == ["Dre", "Mel-Man"]


def test_un_numero_de_fiche_repris_bloque(fiches):
    dm, gardee, absorbee = fiches
    assert dm.merge_tracks(gardee, absorbee)
    with dm.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO tracks (id, artist_id, title) SELECT :i, artist_id, 'Autre' FROM tracks LIMIT 1"
            ),
            {"i": absorbee},
        )
    avant = _contenu(dm.db_path)
    assert defaire_fusion.defaire(dm, _journal(dm), apply=True, malgre_ecarts=True) == 1
    assert _contenu(dm.db_path) == avant


def test_sans_journal_ecrit_pas_de_fusion(fiches, monkeypatch):
    dm, gardee, absorbee = fiches
    avant = _contenu(dm.db_path)

    def _plein(*a, **k):
        raise OSError("disque plein")

    monkeypatch.setattr(jf.gzip, "open", _plein)
    assert dm.merge_tracks(gardee, absorbee) is False
    assert _contenu(dm.db_path) == avant


def test_une_fusion_refusee_ne_laisse_pas_de_journal(fiches):
    dm, gardee, absorbee = fiches
    assert dm.merge_tracks(absorbee, gardee) is False  # perdrait la page Genius
    assert not jf.dossier_du_journal(dm.db_path).exists()


def test_un_blob_traverse_le_journal():
    assert jf._decoder(jf._coder(b"\x00\xff")) == b"\x00\xff"
    assert jf._decoder(jf._coder(1.1)) == 1.1
