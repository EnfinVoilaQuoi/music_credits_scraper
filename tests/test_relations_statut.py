"""Statut des liens d'artiste (e26) et nature des disques (`albums.record_type`).

Ce que ces tests gardent : un lien PROPOSÉ ou REFUSÉ ne se LIT jamais comme un
confirmé (sinon un alias douteux ferait rattacher une certification), proposer
ne touche jamais l'existant (le refus est une mémoire), et une nature saisie à
la main n'est jamais écrasée par un run Deezer.
"""

import sqlite3
from contextlib import closing

import pytest
from sqlalchemy import create_engine

from alembic import command
from src.models import Artist, ArtistRelation
from src.persistence.bootstrap import make_alembic_config
from tests.aide_disques import poser_disque


def _artiste(dm, nom):
    a = Artist(name=nom)
    a.id = dm.save_artist(a)
    return a


def _rel(nom, kind="alias", **kw):
    return ArtistRelation(related_name=nom, kind=kind, **kw)


# ── Migration ────────────────────────────────────────────────────────────────


def test_e26_existing_links_read_as_confirmed(tmp_path):
    db = tmp_path / "m.db"
    engine = create_engine(f"sqlite:///{db}")
    with engine.begin() as conn:
        command.upgrade(make_alembic_config(conn), "e25_lignes_soeurs")
    with closing(sqlite3.connect(db)) as c, c:
        c.execute("INSERT INTO artists (name) VALUES ('Isha')")
        c.execute(
            "INSERT INTO artist_relations (artist_id, related_name, kind) VALUES (1, 'Psmaker', 'alias')"
        )
        c.execute("INSERT INTO albums (title, artist_id) VALUES ('Labrador bleu', 1)")
    with engine.begin() as conn:
        command.upgrade(make_alembic_config(conn), "e26_statut_album")
    with closing(sqlite3.connect(db)) as c:
        assert c.execute("SELECT status, detail FROM artist_relations").fetchone() == (
            "confirmed",
            None,
        )
        assert c.execute("SELECT record_type, record_type_source FROM albums").fetchone() == (
            None,
            None,
        )
    engine.dispose()


# ── Liens : proposer, arbitrer, lire ─────────────────────────────────────────


class TestProposer:
    def test_propose_inserts_only_when_absent_by_normalised_name(self, data_manager):
        a = _artiste(data_manager, "Swing")
        n = data_manager.propose_artist_relations(
            a.id,
            [
                _rel("L'Or du Commun", kind="member_of", source="musicbrainz"),
                _rel("L'Or Du Commun", kind="member_of", source="discogs"),
                _rel("Swing Jr", detail="Artist name"),
            ],
        )
        assert n == 2
        tous = data_manager.get_artist_relations(a.id, status=None)
        assert {(r.related_name, r.status) for r in tous} == {
            ("L'Or du Commun", "proposed"),
            ("Swing Jr", "proposed"),
        }
        assert next(r for r in tous if r.related_name == "Swing Jr").detail == "Artist name"
        # Second passage : rien de neuf.
        assert data_manager.propose_artist_relations(a.id, [_rel("Swing Jr")]) == 0

    def test_propose_never_touches_confirmed_or_refused(self, data_manager):
        a = _artiste(data_manager, "Isha")
        data_manager.record_artist_relations(a.id, [_rel("Psmaker", source="manual")])
        data_manager.propose_artist_relations(a.id, [_rel("Isha Bis")])
        assert data_manager.set_relation_status(a.id, "Isha Bis", "alias", "refused")
        # Le run repasse avec les deux : aucune ligne ne bouge.
        assert data_manager.propose_artist_relations(a.id, [_rel("Psmaker"), _rel("Isha Bis")]) == 0
        statuts = {r.related_name: r.status for r in data_manager.get_artist_relations(a.id, None)}
        assert statuts == {"Psmaker": "confirmed", "Isha Bis": "refused"}

    def test_info_status_and_vocabulary(self, data_manager):
        a = _artiste(data_manager, "Mac Miller")
        n = data_manager.propose_artist_relations(
            a.id, [_rel("Malcolm McCormick", detail="Legal name")], status="info"
        )
        assert n == 1
        assert data_manager.get_artist_relations(a.id, status="info")[0].detail == "Legal name"
        with pytest.raises(ValueError):
            data_manager.propose_artist_relations(a.id, [_rel("x")], status="confirmed")
        with pytest.raises(ValueError):
            data_manager.set_relation_status(a.id, "x", "alias", "peut-être")


class TestArbitrer:
    def test_confirming_a_proposal_sets_status_and_date(self, data_manager):
        a = _artiste(data_manager, "Isha")
        data_manager.propose_artist_relations(a.id, [_rel("Psmaker", source="musicbrainz")])
        assert data_manager.get_artist_relations(a.id) == []
        # Confirmer par l'écrivain historique : la ligne PASSE en confirmé.
        data_manager.record_artist_relations(a.id, [_rel("Psmaker", source="musicbrainz")])
        [r] = data_manager.get_artist_relations(a.id)
        assert r.status == "confirmed" and r.related_name == "Psmaker"
        # Puis refusée : disparaît des lecteurs, reste en mémoire.
        assert data_manager.set_relation_status(a.id, "Psmaker", "alias", "refused")
        assert data_manager.get_artist_relations(a.id) == []
        assert data_manager.get_artist_relations(a.id, "refused")[0].related_name == "Psmaker"
        assert not data_manager.set_relation_status(a.id, "Inconnu", "alias", "refused")

    def test_un_nom_fait_de_symboles_s_arbitre(self, data_manager):
        """« ¥$ » n'a pas de forme normalisée (2026-11-23) : la formation de
        Kanye ne pouvait être ni confirmée ni refusée."""
        from sqlalchemy import text

        a = _artiste(data_manager, "Kanye West")
        with data_manager.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO artist_relations (artist_id, related_name, kind, status) "
                    "VALUES (:a, '¥$', 'member_of', 'proposed')"
                ),
                {"a": a.id},
            )
        assert data_manager.set_relation_status(a.id, "¥$", "member_of", "confirmed", "groupe")
        assert [r.related_name for r in data_manager.get_artist_relations(a.id)] == ["¥$"]

    def test_readers_ignore_non_confirmed(self, data_manager):
        a = _artiste(data_manager, "Isha")
        data_manager.propose_artist_relations(a.id, [_rel("Psmaker")])
        data_manager.propose_artist_relations(
            a.id, [_rel("Malcolm", detail="Legal name")], status="info"
        )
        data_manager.record_artist_relations(a.id, [_rel("ISHA Officiel")])
        assert data_manager.noms_de_lartiste(a.id, "Isha") == {"Isha", "ISHA Officiel"}

    def test_un_alias_trop_court_n_est_pas_un_nom_de_recherche(self, data_manager):
        """« Em » et « M&M » d'Eminem : la RIAA balayait « Em » sans fin (2026-11-02)."""
        a = _artiste(data_manager, "Eminem")
        data_manager.record_artist_relations(
            a.id, [_rel("Em"), _rel("M&M"), _rel("Slim Shady"), _rel("MNM")]
        )
        assert data_manager.noms_de_lartiste(a.id, "Eminem") == {"Eminem", "Slim Shady", "MNM"}

    def test_l_interprete_sous_un_alias_court_est_l_artiste(self, data_manager):
        """« Ye » est Kanye West (2026-12-20) : par égalité, et confirmé seulement."""
        from src.models import Track
        from src.utils.participation import Participation, participation

        a = _artiste(data_manager, "Kanye West")
        data_manager.record_artist_relations(a.id, [_rel("Ye")])
        data_manager.propose_artist_relations(a.id, [_rel("KW")])
        for titre, interprete in (("BULLY", "Ye"), ("Autre", "Ye Ali"), ("Proposé", "KW")):
            t = Track(title=titre, artist=a, primary_artist_name=interprete)
            t.is_featuring, t.secondary_role = True, "Writer"
            data_manager.save_track(t)
        noms = data_manager.noms_de_lartiste(a.id, a.name)
        vus = {t.title: participation(t, noms) for t in data_manager.get_artist_tracks(a.id)}
        assert vus == {
            "BULLY": Participation.PRINCIPAL,
            "Autre": Participation.SECONDAIRE,
            "Proposé": Participation.SECONDAIRE,
        }

    def test_nature_connue_ignores_non_confirmed(self, data_manager):
        a = _artiste(data_manager, "Swing")
        data_manager.propose_artist_relations(
            a.id, [_rel("L'Animalerie", kind="member_of", formation="collectif")]
        )
        assert data_manager.nature_connue_pour("L'Animalerie") is None
        data_manager.set_relation_status(a.id, "L'Animalerie", "member_of", "confirmed")
        assert data_manager.nature_connue_pour("L'Animalerie") == "collectif"


# ── Albums : nature du disque ────────────────────────────────────────────────


class TestRecordType:
    def test_creates_row_without_streams(self, data_manager):
        a = _artiste(data_manager, "Isha")
        # e68 : la nature Deezer va sur l'édition de cet ID, puis au projet.
        poser_disque(data_manager, a.id, "Drôle d'oiseau", deezer_album_id=42)
        assert data_manager.set_album_record_type(a.id, "Drôle d'oiseau", "ep", deezer_album_id=42)
        [alb] = data_manager.get_albums_for_artist(a.id)
        assert alb["record_type"] == "ep" and alb["record_type_source"] == "deezer"
        assert alb["deezer_album_id"] == 42 and alb["record_type_updated"]
        assert alb["spotify_streams"] is None

    def test_manual_beats_deezer(self, data_manager):
        a = _artiste(data_manager, "Isha")
        poser_disque(data_manager, a.id, "Labrador bleu", deezer_album_id=7)
        data_manager.upsert_album(a.id, "Labrador bleu", 1000, 10)
        assert data_manager.set_album_record_type(a.id, "Labrador bleu", "album", source="manual")
        # Deezer écrit la nature de SON édition (e68) ; le projet garde la saisie.
        data_manager.set_album_record_type(a.id, "Labrador bleu", "ep", deezer_album_id=7)
        [alb] = data_manager.get_albums_for_artist(a.id)
        assert (alb["record_type"], alb["record_type_source"]) == ("album", "manual")
        assert alb["deezer_album_id"] == 7  # la fiche est retenue quand même
        assert alb["spotify_streams"] == 1000  # les streams n'ont pas bougé
        # Effacer la saisie manuelle → Deezer reprend la main.
        assert data_manager.set_album_record_type(a.id, "Labrador bleu", None, source="manual")
        assert data_manager.get_albums_for_artist(a.id)[0]["record_type"] == "ep"

    def test_vocabulary_guard(self, data_manager):
        a = _artiste(data_manager, "Isha")
        with pytest.raises(ValueError):
            data_manager.set_album_record_type(a.id, "X", "mixtape")
        with pytest.raises(ValueError):
            data_manager.set_album_record_type(a.id, "X", "ep", source="genius")
        assert not data_manager.set_album_record_type(a.id, "  ", "ep")


# ── e35 : suffixe d'homonyme retiré, alias reclassés (2026-09-23) ────────────


def test_e35_suffixes_et_reclassement(tmp_path):
    db = tmp_path / "m.db"
    engine = create_engine(f"sqlite:///{db}")
    with engine.begin() as conn:
        command.upgrade(make_alembic_config(conn), "e34_inedit")
    lignes = [
        # (related_name, kind, status, detail, source, formation)
        ("667", "member_of", "proposed", None, "musicbrainz", None),
        ("667 (4)", "member_of", "confirmed", None, "discogs", "groupe"),
        ("CFR (2)", "member_of", "proposed", None, "discogs", None),
        ("Moon Man (9)", "alias", "refused", None, "discogs", None),
        ("Moon Man (3)", "alias", "info", "name_variation", "discogs", None),
        ("Sch (2)", "alias", "proposed", "name_variation", "discogs", None),
        ("T. Scott", "alias", "proposed", None, "musicbrainz", None),
        ("Psmaker", "alias", "proposed", "Artist name", "musicbrainz", None),
        ("Page Discogs", "alias", "proposed", None, "discogs", None),
        ("Jacques Webster", "alias", "confirmed", "Legal name", "musicbrainz", None),
        ("Refusé", "alias", "refused", "Search hint", "musicbrainz", None),
    ]
    with closing(sqlite3.connect(db)) as c, c:
        c.execute("INSERT INTO artists (name) VALUES ('SCH')")
        c.executemany(
            "INSERT INTO artist_relations (artist_id, related_name, kind, status, detail, "
            "source, formation) VALUES (1, ?, ?, ?, ?, ?, ?)",
            lignes,
        )
    for _ in range(2):  # idempotent
        with engine.begin() as conn:
            command.upgrade(make_alembic_config(conn), "e35_relations_suffixe_nature")
    with closing(sqlite3.connect(db)) as c:
        etat = {
            r[0]: r[1:]
            for r in c.execute(
                "SELECT related_name, kind, status, formation FROM artist_relations"
            ).fetchall()
        }
    assert etat == {
        # doublon suffixé supprimé, le meilleur statut et la nature survivent
        "667": ("member_of", "confirmed", "groupe"),
        "CFR": ("member_of", "proposed", None),  # renommé
        # deux suffixés d'un même nom : un seul reste, au meilleur statut (info > refused)
        "Moon Man": ("alias", "info", None),
        "Sch": ("alias", "info", None),  # renommé ET reclassé (graphie)
        "T. Scott": ("alias", "info", None),  # MB sans type = graphie
        "Psmaker": ("alias", "proposed", None),  # nom de scène : reste proposé
        "Page Discogs": ("alias", "proposed", None),  # page Discogs = identité
        "Jacques Webster": ("alias", "confirmed", None),  # confirmé : intouché
        "Refusé": ("alias", "refused", None),
    }
    engine.dispose()


class TestEcrivainsParNomNormalise:
    """2026-09-23 : seul `propose_artist_relations` comparait le nom normalisé ;
    confirmer « L'Or Du Commun » (graphie Discogs) quand la base a « L'Or du
    Commun » insérait un DOUBLON, refuser ou oublier ne touchait rien."""

    def test_confirmer_retrouve_la_ligne(self, data_manager):
        a = _artiste(data_manager, "Swing")
        data_manager.propose_artist_relations(a.id, [_rel("L'Or du Commun", kind="member_of")])
        data_manager.record_artist_relations(
            a.id, [_rel("L'Or Du Commun", kind="member_of", formation="groupe")]
        )
        tous = data_manager.get_artist_relations(a.id, status=None)
        assert [(r.related_name, r.status, r.formation) for r in tous] == [
            ("L'Or du Commun", "confirmed", "groupe")
        ]

    def test_statut_et_oubli(self, data_manager):
        a = _artiste(data_manager, "Swing")
        data_manager.propose_artist_relations(a.id, [_rel("L'Or du Commun", kind="member_of")])
        assert data_manager.set_relation_status(a.id, "L'OR DU COMMUN", "member_of", "refused")
        assert data_manager.get_artist_relations(a.id, "refused")[0].related_name == (
            "L'Or du Commun"
        )
        assert not data_manager.set_relation_status(a.id, "L'Or du Commun", "alias", "refused")
        assert data_manager.forget_artist_relation(a.id, "l'or du commun", "member_of")
        assert data_manager.get_artist_relations(a.id, status=None) == []
        assert not data_manager.forget_artist_relation(a.id, "L'Or du Commun", "member_of")
