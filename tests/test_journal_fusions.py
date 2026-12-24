"""Une fusion se défait depuis son journal, sans restaurer la base (2026-12-22)."""

import sqlite3
from contextlib import closing

import pytest
from sqlalchemy import text

from scripts import defaire_fusion
from src.enrichment.observation import Observation
from src.models import Artist, Track
from src.utils import corrections_fiches, editions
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


@pytest.fixture
def edition(data_manager):
    """« Stan » et sa page « Stan (Clean) », que Dido porte aussi."""
    dm, fiches = data_manager, []
    for nom, titre, gid, duree in (
        ("Eminem", "Stan", 1, 400),
        ("Eminem", "Stan (Clean)", 2, 390),
        ("Dido", "Stan (Clean)", 2, 390),
    ):
        a = Artist(name=nom)
        a.id = dm.save_artist(a)
        t = Track(title=titre, artist=a, duration=duree)
        t.genius_id = gid
        t.id = dm.save_track(t)
        dm.upsert_observations(t.id, [Observation("duration", duree, "deezer")])
        fiches.append(t)
    return dm, *fiches


def test_une_edition_absorbee_se_defait_entierement(edition):
    """2026-12-24 : la ligne d'édition restait, les observations de la durée, de
    la date, de l'ISRC et du LRC étaient perdues (écrites hors du journal)."""
    dm, socle, clean, _ = edition
    avant = _contenu(dm.db_path)
    assert editions.absorber(dm, socle, clean)
    assert corrections_fiches.genius_ids_absorbes("Eminem") == {2}
    assert defaire_fusion.defaire(dm, _journal(dm), apply=True, malgre_ecarts=False) == 0
    assert _contenu(dm.db_path) == avant


def test_une_edition_dont_la_fusion_echoue_ne_change_rien(edition, monkeypatch):
    dm, socle, clean, _ = edition
    avant = _contenu(dm.db_path)

    def _plein(*a, **k):
        raise OSError("disque plein")

    monkeypatch.setattr(jf.gzip, "open", _plein)
    assert editions.absorber(dm, socle, clean) is False
    assert _contenu(dm.db_path) == avant


def test_la_soeur_de_l_edition_garde_ses_observations(edition):
    """Seule la ligne de l'artiste est absorbée : Dido garde la sienne."""
    dm, socle, clean, chez_dido = edition
    assert editions.absorber(dm, socle, clean)
    assert [o.value for o in dm.get_observations(chez_dido.id) if o.field == "duration"] == ["390"]


def test_une_fusion_refusee_n_ecrit_rien(fiches):
    dm, gardee, absorbee = fiches
    avant = _contenu(dm.db_path)
    assert dm.merge_tracks(absorbee, gardee) is False  # perdrait la page Genius
    assert _contenu(dm.db_path) == avant


def test_un_doublon_inedit_fusionne_se_defait_avec_sa_consigne(data_manager):
    """La consigne s'écrit dans la fusion, pas après elle (2026-12-24)."""
    from src.services.discographie import fusionner_doublons_inedits

    dm = data_manager
    a = Artist(name="SCH")
    a.id = dm.save_artist(a)
    for gid, titre in ((1, "Gagarine"), (2, "Gagarine (Unreleased)")):
        t = Track(title=titre, artist=a, unreleased=True)
        t.genius_id = gid
        dm.save_track(t)
    avant = _contenu(dm.db_path)
    faites = fusionner_doublons_inedits(dm, a, dm.get_artist_tracks(a.id))
    assert faites == ["Gagarine (Unreleased) → Gagarine"]
    assert corrections_fiches.genius_ids_absorbes("SCH") == {2}
    with dm.engine.connect() as conn:
        plan = jf.planifier(conn.connection.driver_connection, jf.lire(_journal(dm)))
    assert not plan.ecarts and "corrections" in {x["table"] for x in plan.a_ecrire}
    dm.defaire_fusion(plan)
    assert _contenu(dm.db_path) == avant


def test_un_upsert_et_un_replace_repetes_se_journalisent(tmp_path):
    """Essai sur une copie de la vraie base (2026-12-22) : l'UPSERT d'un compteur
    YTM faisait échouer toute fusion."""
    base = tmp_path / "b.db"
    with closing(sqlite3.connect(base)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE o (id INTEGER PRIMARY KEY, c TEXT UNIQUE, v INTEGER)")
        conn.execute("INSERT INTO o VALUES (1, 'a', 1), (2, 'b', 1)")
        conn.commit()
        journal = jf.JournalDeFusion(base, 1, 2)
        journal.ouvrir(conn)
        for v in (2, 3):
            conn.execute(
                "INSERT INTO o (c, v) VALUES ('a', ?) ON CONFLICT(c) DO UPDATE SET v = excluded.v",
                (v,),
            )
            conn.execute("INSERT OR REPLACE INTO o (c, v) VALUES ('b', ?)", (v,))
        journal.clore(conn)
        conn.commit()
        contenu = jf.lire(journal.chemin)
        plan = jf.planifier(conn, contenu)
        assert not plan.ecarts and not plan.bloquants
        jf.appliquer(conn, plan.a_appliquer())
        assert conn.execute("SELECT * FROM o ORDER BY id").fetchall() == [(1, "a", 1), (2, "b", 1)]


def test_un_blob_traverse_le_journal():
    assert jf._decoder(jf._coder(b"\x00\xff")) == b"\x00\xff"
    assert jf._decoder(jf._coder(1.1)) == 1.1
