"""La base contre la dernière page gardée de chaque source (2026-12-26)."""

from __future__ import annotations

import json
from contextlib import closing

import pytest
from sqlalchemy import text

from src.api import spotify_pathfinder as sp
from src.persistence import brut
from src.services import audit as au
from src.services.familles_audit import pages_gardees as familles
from src.utils import pages_gardees as pg
from tests.aide_fiches import artiste_en_base

GENIUS = pg.URL_GENIUS


@pytest.fixture
def garder(tmp_path, monkeypatch):
    """`garder(source, url, objet, params)` : une réponse au brut, comme un run."""
    brut.fermer()
    monkeypatch.setattr(brut, "CHEMIN", tmp_path / "pages" / "brut.db")

    def poser(source, url, objet, params=None):
        assert source in brut.SOURCES_ACTIVES
        brut.consigner(source, url, 200, json.dumps(objet).encode(), params)

    yield poser
    brut.fermer()


def _sql(dm, requete, **p):
    with dm.engine.begin() as conn:
        return conn.execute(text(requete), p).lastrowid


def _fiche(dm, artiste, titre, **colonnes) -> int:
    tid = _sql(
        dm,
        "INSERT INTO tracks (artist_id, title, created_at, updated_at) "
        "VALUES (:a, :t, '2026-12-01', '2026-12-01')",
        a=artiste.id,
        t=titre,
    )
    for colonne, valeur in colonnes.items():
        _sql(dm, f"UPDATE tracks SET {colonne} = :v WHERE id = :i", v=valeur, i=tid)
    return tid


def _credit(dm, fiche, nom, role, gid=None):
    _sql(
        dm,
        "INSERT INTO credits (track_id, name, role, source, genius_artist_id) "
        "VALUES (:t, :n, :r, 'genius', :g)",
        t=fiche,
        n=nom,
        r=role,
        g=gid,
    )


def _mesure(dm, fiche, champ, source, valeur):
    _sql(
        dm,
        "INSERT INTO observations (track_id, field, value, source, seen_at) "
        "VALUES (:t, :f, :v, :s, '2026-12-01')",
        t=fiche,
        f=champ,
        v=valeur,
        s=source,
    )


def _cas(dm, famille=familles.ecarts_avec_les_pages):
    with closing(au._connexion(dm.db_path)) as c:
        return [(x.famille, x.nature) for x in famille(c, au._pistes(c, None))]


def _deezer(garder, id_=1, titre="Un", artiste="Isha", duree=200, isrc="FR1"):
    garder(
        "deezer",
        f"https://api.deezer.com/track/{id_}",
        {"id": id_, "title": titre, "duration": duree, "isrc": isrc, "artist": {"name": artiste}},
    )


def _spotify(garder, titre="Un", artiste="Isha", ms=200_000, compteur="1000"):
    garder(
        sp.SOURCE,
        sp.URL_REQUETES,
        {
            "trackUnion": {
                "__typename": "Track",
                "id": "SP",
                "name": titre,
                "playcount": compteur,
                "duration": {"totalMilliseconds": ms},
                "firstArtist": {"items": [{"profile": {"name": artiste}}]},
            }
        },
        sp._parametres("getTrack", {"uri": "spotify:track:SP"}),
    )


def _genius(garder, principal=(7, "Isha"), producteurs=(), invites=()):
    personnes = lambda ps: [{"id": i, "name": n} for i, n in ps]  # noqa: E731
    garder(
        "genius_api",
        GENIUS.format(id=5),
        {
            "response": {
                "song": {
                    "title": "Un",
                    "primary_artist": {"id": principal[0], "name": principal[1]},
                    "producer_artists": personnes(producteurs),
                    "featured_artists": personnes(invites),
                }
            }
        },
    )


@pytest.fixture
def isha(data_manager):
    a = artiste_en_base(data_manager, "Isha")
    _sql(data_manager, "UPDATE artists SET genius_id = 7 WHERE id = :i", i=a.id)
    return a


def test_sans_brut_rien_ne_se_dit(data_manager, isha, garder):
    _fiche(data_manager, isha, "Un", deezer_id="1")
    assert _cas(data_manager) == [] and _cas(data_manager, familles.albums_d_un_autre) == []


class TestPlateformes:
    @pytest.mark.parametrize(
        ("titre", "artiste", "dit"),
        [
            ("Un", "Un Homonyme", ("artiste_de_la_page", "decision")),
            ("Un", "Bs Adebisi", None),  # « B.S. Adebisi », principal de la fiche
            ("Autre graphie", "ISHA", None),
            ("Autre", "Un Homonyme", ("page_d_un_autre", au.ERREUR)),
        ],
    )
    def test_la_page_d_un_autre(self, data_manager, isha, garder, titre, artiste, dit):
        ids = {"deezer_id": "1", "spotify_id": "SP", "primary_artist_name": "B.S. Adebisi"}
        _fiche(data_manager, isha, "Un", **ids)
        _deezer(garder, titre=titre, artiste=artiste)
        _spotify(garder, titre=titre, artiste=artiste)
        assert _cas(data_manager) == ([dit] * 2 if dit else [])

    def test_un_nom_des_credits_suffit(self, data_manager, isha, garder):
        """Le morceau d'un autre, où l'artiste n'est que producteur."""
        f = _fiche(data_manager, isha, "Un", deezer_id="1")
        _credit(data_manager, f, "Ol Zico", "Primary Artist")
        _deezer(garder, titre="Une tout autre graphie", artiste="Ol Zico")
        assert _cas(data_manager) == []

    def test_une_piste_retiree_ne_dit_rien(self, data_manager, isha, garder):
        """« Spectre » : Spotify la rend encore, sans titre, par « Various Artists »."""
        _fiche(data_manager, isha, "Un", spotify_id="SP")
        _spotify(garder, titre="", artiste="Various Artists", ms=0)
        assert _cas(data_manager) == []

    @pytest.mark.parametrize(("duree", "vus"), [(203, 0), (270, 1)])
    def test_la_duree_de_la_meme_source(self, data_manager, isha, garder, duree, vus):
        f = _fiche(data_manager, isha, "Un", deezer_id="1", spotify_id="SP", isrc="FR1")
        for source in ("deezer", "spotify_web"):
            _mesure(data_manager, f, "duration", source, duree)
        _deezer(garder)
        _spotify(garder)
        assert _cas(data_manager) == [("mesure_dementie", au.ERREUR)] * 2 * vus

    @pytest.mark.parametrize(("en_base", "vus"), [(100, 1), (950, 0), (50_000, 0)])
    def test_un_compteur_ne_baisse_pas(self, data_manager, isha, garder, en_base, vus):
        """Au-dessus de la page, il a grandi depuis : « Bébé Lion », 2 684 à sa sortie."""
        f = _fiche(data_manager, isha, "Un", spotify_id="SP")
        _mesure(data_manager, f, "spotify_streams", "spotify_web", en_base)
        _spotify(garder)
        assert len(_cas(data_manager)) == vus

    def test_l_isrc_de_la_page(self, data_manager, isha, garder):
        _fiche(data_manager, isha, "Un", deezer_id="1", isrc="fr1")
        _deezer(garder)
        assert _cas(data_manager) == []
        _sql(data_manager, "UPDATE tracks SET isrc = 'US9'")
        assert _cas(data_manager) == [("mesure_dementie", au.ERREUR)]


class TestGenius:
    def test_les_credits_que_la_page_a_en_plus(self, data_manager, isha, garder):
        """« We Major » : ni Nas ni Really Doe."""
        f = _fiche(data_manager, isha, "Un", genius_id=5)
        _credit(data_manager, f, "Stan", "Producer", 1)
        _credit(data_manager, f, "Nas", "Writer", 2)
        _genius(garder, producteurs=[(1, "Stan Smith")], invites=[(2, "Nas")])
        with closing(au._connexion(data_manager.db_path)) as c:
            (cas,) = familles.ecarts_avec_les_pages(c, au._pistes(c, None))
        assert (cas.famille, cas.nature) == ("credit_de_la_page", "run")
        assert "Nas (Featured Artist)" in cas.libelle and "Stan" not in cas.libelle

    def test_une_page_web_plus_recente_fait_foi(self, data_manager, isha, garder):
        f = _fiche(data_manager, isha, "Un", genius_id=5, last_scraped="2026-10-14 20:35:44")
        _genius(garder, producteurs=[(1, "Wheezy")])
        assert _cas(data_manager) == [("credit_de_la_page", "run")]
        _sql(data_manager, "UPDATE tracks SET last_scraped = '2099-01-01' WHERE id = :i", i=f)
        assert _cas(data_manager) == []

    def test_ce_qui_n_est_pas_un_manque(self, data_manager, isha, garder):
        f = _fiche(data_manager, isha, "Un", genius_id=5)
        _credit(data_manager, f, "Therapy 2093", "Producer")
        _sql(
            data_manager,
            "INSERT INTO refus (cle_fiche, genius_id, artiste, titre, nature, valeur) "
            "VALUES ('g5', 5, 'Isha', 'Un', 'credit', :v)",
            v=json.dumps(["refuse a la main", "Producer"]),
        )
        _genius(
            garder,
            producteurs=[(3, "Therapy"), (4, "Deleted Artist 2"), (6, "Refusé à la main")],
            invites=[(7, "Isha")],
        )
        assert _cas(data_manager) == []

    @pytest.mark.parametrize(
        ("principal", "vus"), [((7, "Isha"), 1), ((9, "RIVKA"), 0), ((8, "Un Tiers"), 0)]
    )
    def test_l_artiste_redevenu_principal(self, data_manager, isha, garder, principal, vus):
        """Un tiers à la place d'un tiers se corrige à la discographie suivante."""
        _fiche(data_manager, isha, "Un", genius_id=5, primary_artist_name="RIVKA")
        _genius(garder, principal)
        assert _cas(data_manager) == [("principal_de_la_page", au.ERREUR)] * vus


def test_l_album_deezer_devenu_un_autre_disque(data_manager, isha, garder):
    """Deezer réattribue ses numéros. Une fiche dans la liste : le même disque, renommé."""
    parution = _sql(
        data_manager,
        "INSERT INTO releases (artist_id, title, scope, identity_key, status, deezer_album_id, "
        "created_at, updated_at) VALUES (:a, 'Perfectionist', 'own', 'k', 'confirmed', 9, "
        "'2026-12-01', '2026-12-01')",
        a=isha.id,
    )
    f = _fiche(data_manager, isha, "Un", deezer_id="1")
    _sql(
        data_manager,
        "INSERT INTO release_tracks (release_id, track_id, source, matched_by, created_at, "
        "updated_at) VALUES (:r, :t, 'deezer', 'identified', '2026-12-01', '2026-12-01')",
        r=parution,
        t=f,
    )
    url = "https://api.deezer.com/album/9"
    garder("deezer", url, {"title": "Shopping Music 2027", "tracks": {"data": [{"id": 1}]}})
    assert _cas(data_manager, familles.albums_d_un_autre) == []
    garder("deezer", url, {"title": "Shopping Music 2027", "tracks": {"data": [{"id": 2}]}})
    assert _cas(data_manager, familles.albums_d_un_autre) == [("page_d_un_autre", au.ERREUR)]


def test_la_discographie_rend_le_principal(data_manager, isha):
    from src.services.discographie import _rendre_a_l_artiste

    for titre, gid, principal in (("A", 1, "RIVKA"), ("B", 2, "RIVKA"), ("C", 3, "ISHA")):
        _fiche(
            data_manager, isha, titre, genius_id=gid, primary_artist_name=principal, is_featuring=1
        )
    fiches = data_manager.get_artist_tracks(isha.id)
    assert _rendre_a_l_artiste(data_manager, isha, fiches, {1, 3}) == 1
    relues = {t.title: t for t in data_manager.get_artist_tracks(isha.id)}
    assert (relues["A"].primary_artist_name, relues["A"].is_featuring) == (None, False)
    assert relues["B"].primary_artist_name == "RIVKA" and relues["B"].is_featuring


@pytest.mark.parametrize(("duree", "vus"), [(207, 0), (120, 1)])
def test_la_page_embed_quand_il_n_y_a_qu_elle(data_manager, isha, garder, duree, vus):
    """« 02:00 » de SCH : 120 s en base, le titre lu comme une durée ; 197 s sur la page."""
    from src.scrapers.spotify_id_scraper_v2 import SpotifyIDScraper

    f = _fiche(data_manager, isha, "Un", spotify_id="SP")
    _mesure(data_manager, f, "duration", "spotify_web", duree)
    entite = {"name": "Un", "duration": 197_000, "artists": [{"name": "Isha"}]}
    page = {"props": {"pageProps": {"state": {"data": {"entity": entite}}}}}
    html = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(page)}</script>'
    brut.consigner("spotify_embed", SpotifyIDScraper._url_embed("SP"), 200, html.encode())
    assert _cas(data_manager) == [("mesure_dementie", au.ERREUR)] * vus


@pytest.mark.parametrize(
    ("nom", "vus"), [("Jean-Michel Jarre", 1), ("ISHA", 0), ("La Formation", 0)]
)
def test_le_profil_spotify_d_un_autre(data_manager, isha, garder, nom, vus):
    """« Jean XVI », absent de Spotify, avait reçu le profil de Jean-Michel Jarre."""
    _fiche(data_manager, isha, "Un")
    _sql(data_manager, "UPDATE artists SET spotify_id = 'AR'")
    _sql(
        data_manager,
        "INSERT INTO artist_relations (artist_id, kind, related_name, status, created_at) "
        "VALUES (:a, 'member_of', 'La Formation', 'confirmed', '2026')",
        a=isha.id,
    )
    params = sp._parametres(sp.OP_ARTISTE, sp.variables_artiste("AR"))
    page = {"artistUnion": {"__typename": "Artist", "id": "AR", "profile": {"name": nom}}}
    garder(sp.SOURCE, sp.URL_REQUETES, page, params)
    dits = _cas(data_manager, familles.profils_d_un_autre)
    assert dits == [("profil_d_un_autre", au.ERREUR)] * vus
