"""La base contre la dernière page gardée de chaque source (2026-12-26)."""

from __future__ import annotations

import json
from contextlib import closing
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from src.api import spotify_pathfinder as sp
from src.persistence import brut
from src.services import audit as au
from src.services.familles_audit import pages_gardees as familles
from src.utils import pages_gardees as pg
from src.utils.numeros_de_piste import numeroter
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


_LABELS = [(3, "Bendo Music"), (4, "DKZ Record")]


def _samples(*titres):
    chansons = [{"title": t, "url": f"https://genius.com/{t}"} for t in titres]
    return {"relationship_type": "samples", "songs": chansons}


def _genius(garder, principal=(7, "Isha"), producteurs=(), invites=(), **autres):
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
                    **autres,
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
        f = _fiche(data_manager, isha, "Un", genius_id=5, last_scraped=datetime.now())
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
        # Le même run lit l'API, puis la page web : elle n'en sait pas plus.
        peu_apres = (datetime.now() + timedelta(hours=3)).isoformat(" ")
        _sql(data_manager, "UPDATE tracks SET last_scraped = :q WHERE id = :i", q=peu_apres, i=f)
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

    def test_tous_les_roles_se_comparent(self, data_manager, isha, garder):
        """« DKZ Record » (Label) disparu de 13 fiches de Django, sans un mot de l'audit."""
        f = _fiche(data_manager, isha, "Un", genius_id=5)
        _credit(data_manager, f, "Bendo Music", "Label", 3)
        label = {"label": "Label", "artists": [{"id": i, "name": n} for i, n in _LABELS]}
        _genius(garder, custom_performances=[label])
        with closing(au._connexion(data_manager.db_path)) as c:
            (cas,) = familles.ecarts_avec_les_pages(c, au._pistes(c, None))
        assert cas.famille == "credit_de_la_page"
        assert "DKZ Record (Label)" in cas.libelle and "Bendo" not in cas.libelle

    @pytest.mark.parametrize(
        ("scrape", "source", "autres", "gid", "vus"),
        [
            ("2026-10-14 20:35:44", "genius", None, 2, 1),
            ("2026-10-14 20:35:44", "genius", "genius_api", 2, 1),
            # Lue avant que la date se note (« Freestyle Couvre Feu » de Damso).
            (None, "genius", None, 2, 1),
            # Discogs le donne aussi : il ne dépend plus de Genius.
            ("2026-10-14 20:35:44", "genius", "discogs", 2, 0),
            # Sans page Genius : l'API ne donne jamais cette personne.
            ("2026-10-14 20:35:44", "genius", None, None, 0),
            # La page web, plus récente, le porte encore.
            ("2099-01-01", "genius", None, 2, 0),
        ],
    )
    def test_ce_que_genius_a_retire(
        self, data_manager, isha, garder, scrape, source, autres, gid, vus
    ):
        """« FRIED » : Ty Dolla $ign, producteur que la page n'a plus."""
        f = _fiche(data_manager, isha, "Un", genius_id=5, last_scraped=scrape)
        _credit(data_manager, f, "Stan", "Producer", 1)
        _credit(data_manager, f, "Ty Dolla $ign", "Producer", gid)
        _sql(
            data_manager,
            "UPDATE credits SET source = :s, confirme_par = :c WHERE name LIKE 'Ty%'",
            s=source,
            c=autres,
        )
        _genius(garder, producteurs=[(1, "Stan")])
        assert _cas(data_manager) == [("credit_retire_de_la_page", "run")] * vus

    @pytest.mark.parametrize(
        ("affiches", "vus"),
        [
            ({"Producer": "Stan"}, ["credit_retire_de_la_page"]),
            # La page relue, par une ligne sœur ou après l'API, a raison contre elle.
            ({"Producer": "Stan", "Label": "Delabel"}, []),
            (
                {"Producer": "Stan", "Label": "Delabel", "Guitar": "Paco"},
                ["credit_de_la_page"],
            ),
        ],
    )
    def test_la_page_web_gardee_tranche(self, data_manager, isha, garder, affiches, vus):
        url = "https://genius.com/un"
        f = _fiche(data_manager, isha, "Un", genius_id=5, genius_url=url)
        _credit(data_manager, f, "Stan", "Producer", 1)
        _credit(data_manager, f, "Delabel", "Label", 2)
        guitare = [{"label": "Guitar", "artists": [{"id": 3, "name": "Paco"}]}]
        _genius(garder, producteurs=[(1, "Stan")], custom_performances=guitare)
        blocs = "".join(
            f'<div class="Credit__Container"><div class="Credit__Label">{role}</div>'
            f'<div class="Credit__Contributor"><a href="/a">{nom}</a></div></div>'
            for role, nom in affiches.items()
        )
        brut.consigner("genius_scrape", url, 200, f"<html>{blocs}</html>".encode())
        assert [famille for famille, _ in _cas(data_manager)] == vus

    def test_une_fiche_desactivee_n_attend_aucune_relecture(self, data_manager, isha, garder):
        f = _fiche(data_manager, isha, "Un", genius_id=5)
        _genius(garder, producteurs=[(1, "Stan")], song_relationships=[_samples("deux")])
        assert len(_cas(data_manager)) == 2
        sans = lambda c, ps: familles.ecarts_avec_les_pages(c, ps, {f})  # noqa: E731
        assert _cas(data_manager, sans) == []

    def test_les_samples_de_la_page(self, data_manager, isha, garder):
        f = _fiche(data_manager, isha, "Un", genius_id=5)
        _genius(garder, song_relationships=[_samples("Neuf")])
        assert _cas(data_manager) == [("lien_de_la_page", "run")]
        posee = {"type": "samples", "title": "Neuf", "url": "https://genius.com/Neuf"}
        _sql(
            data_manager,
            "UPDATE tracks SET relationships = :r WHERE id = :i",
            r=json.dumps([posee]),
            i=f,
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


# ── Dates, BPM, paroles, LRC, numéros (2026-12-26) ──────────────────────────
def _page_deezer(garder, piste, album, titre_album="Sales Gones"):
    garder(
        "deezer",
        pg.URL_DEEZER.format(genre="track", id=1),
        {
            "title": "Un",
            "artist": {"name": "Isha"},
            "duration": 200,
            "release_date": piste,
            "album": {"title": titre_album, "release_date": album},
        },
    )


@pytest.mark.parametrize(
    ("piste", "album", "titre", "vus"),
    [
        ("2022-09-10", "2012-03-22", "Sales Gones", [("date_de_remise_en_ligne", "erreur")]),
        # Une réédition garde la date du disque d'origine et ajoute des pistes neuves.
        ("2022-09-10", "2012-03-22", "Sales Gones (Expanded Edition)", []),
        ("2012-11-01", "2012-03-22", "Sales Gones", []),
        # Sa page dit maintenant tout autre chose.
        ("2024-01-01", "2024-02-01", "Sales Gones", [("mesure_dementie", "run")]),
        ("2022-09-20", "2022-10-01", "Sales Gones", []),
        ("0000-00-00", "0000-00-00", "Sales Gones", []),
    ],
)
def test_la_date_deezer(data_manager, isha, garder, piste, album, titre, vus):
    date = "2012-11-01" if piste == "2012-11-01" else "2022-09-10"
    f = _fiche(data_manager, isha, "Un", deezer_id=1, release_date=date)
    _mesure(data_manager, f, "release_date", "deezer", date)
    _page_deezer(garder, piste, album, titre)
    assert _cas(data_manager) == vus
    # Datée par Genius, la fiche ne porte pas la date de Deezer.
    _mesure(data_manager, f, "release_date", "genius", date)
    assert _cas(data_manager) == []


def test_la_remise_en_ligne_n_entre_plus(monkeypatch):
    from src.api.deezer_api import DeezerAPI

    lue = {"id": 1, "release_date": "2022-09-10", "album": {"title": "Sales Gones"}}
    lire = DeezerAPI.__new__(DeezerAPI).extract_enrichment_data
    assert lire(lue)["deezer_release_date"] == "2022-09-10"
    lue["album"]["release_date"] = "2012-03-22"
    assert lire(lue)["deezer_release_date"] == "2012-03-22"


def test_le_script_corrige_la_remise_en_ligne(data_manager, isha, garder, monkeypatch):
    from scripts import corriger_dates_remise_en_ligne as script

    f = _fiche(data_manager, isha, "Un", deezer_id=1, release_date="2022-09-10")
    _mesure(data_manager, f, "release_date", "deezer", "2022-09-10")
    _page_deezer(garder, "2022-09-10", "2012-03-22")
    sauvegardes = []

    class Sauvegarde:
        def create_backup(self, nom):
            return sauvegardes.append(nom) or nom

    monkeypatch.setattr("src.utils.database_backup.get_backup_manager", Sauvegarde)
    monkeypatch.setattr("src.utils.data_manager.DataManager", lambda: data_manager)
    lire = text("SELECT substr(release_date, 1, 10) FROM tracks WHERE id = :i")

    def en_base():
        with data_manager.engine.connect() as c:
            return c.execute(lire, {"i": f}).scalar()

    assert script.main([]) == 0
    assert (en_base(), sauvegardes) == ("2022-09-10", [])
    assert script.main(["--apply"]) == 0
    assert (en_base(), len(sauvegardes)) == ("2012-03-22", 1)
    assert _cas(data_manager) == []


@pytest.mark.parametrize(
    ("affichee", "vue_le", "vus"),
    [
        ("May 4, 2015", "2026-12-01", [("mesure_dementie", "erreur")]),
        ("2023", "2026-12-01", []),
        # Écrite après la page gardée : à relire.
        ("May 4, 2015", "2099-01-01", [("mesure_dementie", "run")]),
    ],
)
def test_la_date_genius(data_manager, isha, garder, affichee, vue_le, vus):
    f = _fiche(data_manager, isha, "Un", genius_id=5, release_date="2023-01-01")
    _mesure(data_manager, f, "release_date", "genius", "2023")
    _sql(data_manager, "UPDATE observations SET seen_at = :v", v=vue_le)
    song = {"title": "Un", "release_date_for_display": affichee, "primary_artist": {}}
    garder("genius_api", GENIUS.format(id=5), {"response": {"song": song}})
    assert _cas(data_manager) == vus


@pytest.mark.parametrize(
    ("bpm", "ton", "vus"),
    [(90, 1, 0), (91, 1, 0), (180, 1, 1), (90, 6, 1)],
)
def test_les_mesures_de_reccobeats(data_manager, isha, garder, bpm, ton, vus):
    f = _fiche(data_manager, isha, "Un", isrc="FR1")
    _mesure(data_manager, f, "bpm", "reccobeats", bpm)
    _mesure(data_manager, f, "key", "reccobeats", ton)
    page = {"tempo": 89.96, "key": 1, "isrc": "FR1", "href": "https://open.spotify.com/track/s"}
    garder("reccobeats", pg.URL_RECCOBEATS + "abc/audio-features", page)
    assert len(_cas(data_manager, familles.mesures_reccobeats)) == vus


COUPLET = "\n".join(f"Voici la ligne numero {n} du couplet {n * 7}" for n in range(20))


AUTRE_TEXTE = "Rien de commun avec cela, juste quelques vers sans aucun rapport entre eux, vraiment"


def _page_web(garder, paroles):
    corps = paroles.replace("\n", "<br/>")
    entete = '<div data-exclude-from-selection="true"><div>12 Contributors</div> Un Lyrics</div>'
    image = '<span data-exclude-from-selection="true"><img src="x"/></span>'
    page = (
        f'<html><div data-lyrics-container="true" class="x">{entete}{image}{corps}</div>'
        "<div>LyricsFooter You might also like autre chose</div></html>"
    )
    brut.consigner("genius_scrape", "https://genius.com/un", 200, page.encode())


@pytest.mark.parametrize(
    ("titre", "en_base", "vus"),
    [
        ("Un", COUPLET, []),
        ("Un", COUPLET[: len(COUPLET) // 2], ["run"]),
        ("Un", None, ["run"]),
        ("Un (Instrumental)", None, []),
        ("Un", "\n".join(f"Un tout autre texte, vers {n}" for n in "abcdefghijkl"), ["erreur"]),
    ],
)
def test_les_paroles_de_leur_page(data_manager, isha, garder, titre, en_base, vus):
    source = "genius" if en_base else None
    _fiche(
        data_manager,
        isha,
        titre,
        genius_url="https://genius.com/un",
        lyrics=en_base,
        lyrics_source=source,
    )
    _page_web(garder, COUPLET)
    with closing(au._connexion(data_manager.db_path)) as c:
        cas = au.paroles_de_leur_page(au._pistes(c, None))
    assert [x.nature for x in cas] == vus


def test_le_texte_d_un_morceau_cache_ne_manque_pas(data_manager, isha, garder):
    """« Quidam » de Vald : sa page porte aussi « Nichon », qui a sa fiche."""
    _fiche(
        data_manager,
        isha,
        "Un",
        genius_url="https://genius.com/un",
        lyrics=COUPLET[: len(COUPLET) // 2],
        lyrics_source="genius",
        relationships='[{"type": "morceau_cache", "title": "Deux", "coupure": "[Deux]"}]',
    )
    _page_web(garder, COUPLET)
    with closing(au._connexion(data_manager.db_path)) as c:
        assert au.paroles_de_leur_page(au._pistes(c, None)) == []


@pytest.mark.parametrize(
    ("paroles", "titre_lu", "duree", "vus"),
    [
        (COUPLET, "Un", None, []),
        (AUTRE_TEXTE, "Un", None, ["erreur"]),
        (None, "Un", None, []),
        (None, "Deux", None, ["decision"]),
        # La même durée : LRCLIB l'écrit autrement, c'est le même enregistrement.
        (None, "Deux", 200, []),
    ],
)
def test_le_lrc_d_un_autre(data_manager, isha, garder, paroles, titre_lu, duree, vus):
    lrc = "\n".join(f"[00:{n:02d}.00]{x}" for n, x in enumerate(COUPLET.split("\n")))
    _fiche(
        data_manager,
        isha,
        "Un",
        lyrics=paroles,
        lyrics_source="genius" if paroles else None,
        lyrics_synced=lrc,
        lyrics_synced_source="LRCLIB",
        duration=duree,
    )
    params = {"artist_name": "Isha", "track_name": "Un"}
    reponse = [{"trackName": titre_lu, "artistName": "Isha", "duration": 201, "syncedLyrics": lrc}]
    garder("lrclib", pg.URL_LRCLIB + "/search", reponse, params)
    with closing(au._connexion(data_manager.db_path)) as c:
        cas = au.lrc_d_un_autre(au._pistes(c, None))
    assert [x.nature for x in cas] == vus


@pytest.mark.parametrize(
    ("en_base", "titre_en_place", "vus"),
    [(10, "Un", 0), (1, "Autre", 1), (1, "Un (Clean)", 0)],
)
def test_le_numero_de_la_liste_deezer(data_manager, isha, garder, en_base, titre_en_place, vus):
    f = _fiche(data_manager, isha, "Un", deezer_id=1)
    r = _sql(
        data_manager,
        "INSERT INTO releases (artist_id, title, deezer_album_id, status, identity_key) "
        "VALUES (:a, 'Disque', 9, 'confirmed', 'k9')",
        a=isha.id,
    )
    _sql(
        data_manager,
        "INSERT INTO release_tracks (release_id, track_id, track_number, position_source) "
        "VALUES (:r, :t, :n, 'deezer')",
        r=r,
        t=f,
        n=en_base,
    )
    pistes = [
        {"id": 7, "title": titre_en_place, "disk_number": 1, "track_position": 1},
        {"id": 1, "title": "Un", "disk_number": 1, "track_position": 10},
    ]
    garder("deezer", "https://api.deezer.com/album/9/tracks", {"data": pistes}, {"limit": 100})
    with closing(au._connexion(data_manager.db_path)) as c:
        cas = au.pistes_mal_numerotees(data_manager.engine, au._pistes(c, None))
    assert len(cas) == vus
    # La fin de run remet la piste à sa place.
    assert numeroter(data_manager.engine) == vus
    with closing(au._connexion(data_manager.db_path)) as c:
        assert not au.pistes_mal_numerotees(data_manager.engine, au._pistes(c, None))


@pytest.mark.parametrize(
    ("titre", "date_des_fiches", "deezer", "vus"),
    [
        ("Sales Gones", "2012-03-22", "2012-03-22", 1),
        # Ses fiches portent cette date : c'est l'album Deezer qui se trompe.
        ("Eat At Whitey's", "2022-09-10", "2012-03-22", 0),
        ("Sales Gones (Remastered 2022)", "2012-03-22", "2012-03-22", 0),
        # Une année seule de Deezer, avant tous les morceaux du single.
        ("Prototype / Ghetto Musick", "2003-09-23", "2001-01-01", 0),
        ("Sales Gones", "2012-01-01", "2012-01-01", 1),
    ],
)
def test_la_parution_remise_en_ligne(
    data_manager, isha, garder, titre, date_des_fiches, deezer, vus
):
    f = _fiche(data_manager, isha, "Un", release_date=date_des_fiches)
    r = _sql(
        data_manager,
        "INSERT INTO releases (artist_id, title, deezer_album_id, status, identity_key, "
        "release_date) VALUES (:a, :t, 9, 'confirmed', 'k9', '2022-09-10')",
        a=isha.id,
        t=titre,
    )
    _sql(
        data_manager, "INSERT INTO release_tracks (release_id, track_id) VALUES (:r, :t)", r=r, t=f
    )
    page = {"title": titre, "release_date": deezer, "tracks": {"data": []}}
    garder("deezer", pg.URL_DEEZER.format(genre="album", id=9), page)
    assert len(_cas(data_manager, au.parutions_remises_en_ligne)) == vus


@pytest.mark.parametrize(("source", "vus"), [("genius_media", 1), ("manual", 0)])
def test_une_video_confirmee_a_la_main_garde_sa_duree(data_manager, isha, source, vus):
    """« Souleros [V2] » devenu « Me2 [V2] » sur Genius : sa vidéo garde l'ancien titre."""
    f = _fiche(data_manager, isha, "Me2 [V2]", duration=283)
    _sql(
        data_manager,
        "INSERT INTO track_videos (track_id, video_id, url, title, source) "
        "VALUES (:t, 'V', 'u', 'Kanye West - Souleros', :s)",
        t=f,
        s=source,
    )
    _sql(
        data_manager,
        "INSERT INTO observations (track_id, field, value, source) "
        "VALUES (:t, 'duration', '283', 'youtube_video')",
        t=f,
    )
    cas = [x for x in _cas(data_manager, au.durees) if x[0] == "duree_video"]
    assert len(cas) == vus


# ── Projets sans lien, LRC décalés (décisions utilisateur 2026-12-26) ───────
def _edition(dm, artiste, projet, titre, fiches, scope="own"):
    r = _sql(
        dm,
        "INSERT INTO releases (artist_id, title, status, identity_key, projet_id, scope) "
        "VALUES (:a, :t, 'confirmed', :k, :p, :s)",
        a=artiste.id,
        t=titre,
        k=f"k{titre}{fiches}",
        p=projet,
        s=scope,
    )
    for f in fiches:
        _sql(dm, "INSERT INTO release_tracks (release_id, track_id) VALUES (:r, :t)", r=r, t=f)


@pytest.mark.parametrize(
    ("titre", "scope", "interpretes", "communs", "vus"),
    [
        ("Un autre disque", "own", ("Isha", "Isha"), False, 1),
        ("Un autre disque", "own", ("Isha", "Isha"), True, 0),
        ("Le disque (Deluxe)", "own", ("Isha", "Isha"), False, 0),
        ("Le disque", "appearance", ("William Singe", "Fame on Fire"), False, 1),
        ("Le disque", "appearance", ("Drake", "Drake"), False, 0),
    ],
)
def test_un_projet_sans_lien(data_manager, isha, titre, scope, interpretes, communs, vus):
    f, g = (
        _fiche(data_manager, isha, t, primary_artist_name=n)
        for t, n in zip(("Un", "Deux"), interpretes, strict=True)
    )
    _sql(data_manager, "INSERT INTO projets (id, artist_id, titre) VALUES (1, :a, 'D')", a=isha.id)
    _edition(data_manager, isha, 1, "Le disque", [f], scope)
    _edition(data_manager, isha, 1, titre, [f, g] if communs else [g], scope)
    with closing(au._connexion(data_manager.db_path)) as c:
        cas = au.projets_sans_lien(data_manager.engine, c, au._pistes(c, None))
    assert len(cas) == vus


@pytest.mark.parametrize(
    ("colonnes", "deezer", "ytm", "vus"),
    [
        ({"deezer_id": 1}, None, 19, ["run"]),
        ({}, None, 19, ["indecidable"]),
        ({"deezer_id": 1}, 18.5, 19, []),
        # Deezer sert le même LRC que YouTube Music : une seule voix.
        ({"deezer_id": 1}, 19, 19, ["indecidable"]),
        ({"deezer_id": 1}, None, 1, []),
    ],
)
def test_un_lrc_decale(data_manager, isha, colonnes, deezer, ytm, vus):
    def lrc(decalage):
        return "\n".join(
            f"[00:{n * 2 + decalage:05.2f}]{x}" for n, x in enumerate(COUPLET.split("\n"))
        )

    f = _fiche(data_manager, isha, "Un", lyrics_synced=lrc(0), **colonnes)
    _mesure(data_manager, f, "lyrics_synced", "lrclib", lrc(0))
    _mesure(data_manager, f, "lyrics_synced", "ytmusic", lrc(ytm))
    if deezer:
        _mesure(data_manager, f, "lyrics_synced", "deezer_paroles", lrc(deezer))
    assert [n for _, n in _cas(data_manager, au.lrc_decales)] == vus
