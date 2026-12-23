"""Import d'un album Genius par URL — la route INDIRECTE par l'API authentifiée.

Cassé du 2026-08-24 (Cloudflare sur `genius.com/api`) au 2026-09-15. L'API
authentifiée n'a pas de recherche d'album ; on passe par `/search` (des
MORCEAUX), filtrés GRATUITEMENT sur `primary_artist`, puis `/songs/{id}`
jusqu'à `song.album.url` == l'URL, puis `/albums/{id}` + `/tracks`.
Mesuré sur Josman « M.A.N » : 9 requêtes, 9,7 s, 19 morceaux.
"""

from types import SimpleNamespace

import pytest
import requests

from src.api.genius_api import GeniusAPI
from src.models import Artist, Track
from src.observability import source_usage
from src.observability.issues import IssueKind
from src.services.tracklists_genius import importer_album

URL = "https://genius.com/albums/Josman/M-a-n-black-roses-lost-feelings"


class _Reponse:
    def __init__(self, payload, status=200):
        self._payload, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")

    def json(self):
        return self._payload


def _hit(sid, artiste, titre="T"):
    return {"result": {"id": sid, "title": titre, "primary_artist": {"name": artiste}}}


def _song(album_url, album_id=876733):
    return {"response": {"song": {"album": {"id": album_id, "url": album_url}}}}


class _Api:
    """Sert les routes de l'API authentifiée d'après un plan ; journalise."""

    def __init__(self, recherches, songs, album=None, tracks=None):
        self.recherches, self.songs = recherches, songs
        self.album = album or {
            "response": {
                "album": {
                    "id": 876733,
                    "name": "M.A.N",
                    "artist": {"name": "Josman"},
                    "release_date": "2022-03-18",
                    "cover_art_url": "cover",
                }
            }
        }
        self.tracks = (
            tracks
            if tracks is not None
            else {
                "response": {
                    "tracks": [
                        {
                            "number": 1,
                            "song": {"id": 1, "title": "Intro", "lyrics_state": "complete"},
                        },
                        {
                            "number": 2,
                            "song": {"id": 2, "title": "POP", "lyrics_state": "incomplete"},
                        },
                        {"number": 3, "song": {}},  # sans id : ignoré
                    ]
                }
            }
        )
        self.appels = []

    def __call__(self, source, url, params=None, headers=None, timeout=None):
        self.appels.append((url.rsplit("api.genius.com", 1)[-1], (params or {}).get("q")))
        if url.endswith("/search"):
            r = self.recherches.get(params["q"], [])
            if isinstance(r, Exception):
                raise r
            return _Reponse({"response": {"hits": r}})
        if "/songs/" in url:
            r = self.songs[int(url.rsplit("/", 1)[-1])]
            if isinstance(r, Exception):
                raise r
            return _Reponse(r)
        if url.endswith("/tracks"):
            return (
                _Reponse(self.tracks)
                if not isinstance(self.tracks, Exception)
                else _lever(self.tracks)
            )
        return _Reponse(self.album)


def _lever(e):
    raise e


def _brancher(monkeypatch, api):
    monkeypatch.setattr(source_usage, "requests_get", api)
    monkeypatch.setattr("src.api.genius_api.GENIUS_API_KEY", "cle")
    source_usage.reset()
    return GeniusAPI.__new__(GeniusAPI)


class TestUrl:
    def test_decoupage(self):
        assert GeniusAPI._album_url_parts(URL + "/?x=1") == (
            URL,
            "Josman",
            "M-a-n-black-roses-lost-feelings",
        )
        for mauvaise in (
            "",
            "https://genius.com/Josman-intro-lyrics",
            "https://genius.com/albums/Josman",
        ):
            assert GeniusAPI._album_url_parts(mauvaise) is None

    def test_requetes_de_plus_en_plus_courtes(self):
        assert GeniusAPI._album_queries("Josman", "M-a-n-black-roses-lost-feelings") == [
            "Josman M a n black roses lost feelings",
            "Josman M a n",
            "Josman M a",
            "Josman",
        ]
        assert GeniusAPI._album_queries("Sch", "Jvlivs") == ["Sch Jvlivs", "Sch"]

    def test_filtre_artiste_par_mots_entiers(self):
        assert GeniusAPI._meme_artiste(_hit(1, "Josman"), "Josman")
        assert GeniusAPI._meme_artiste(_hit(1, "L'Or du Commun"), "Lor-du-commun") is False
        assert GeniusAPI._meme_artiste(_hit(1, "Genius France"), "Josman") is False
        assert GeniusAPI._meme_artiste({"result": {}}, "Josman") is False


class TestResolution:
    def test_trouve_au_second_detail_sans_payer_les_hits_etrangers(self, monkeypatch):
        api = _Api(
            recherches={
                "Josman M a n black roses lost feelings": [_hit(10, "Genius France")],
                "Josman M a n": [_hit(11, "Genius France"), _hit(12, "Josman"), _hit(13, "Josman")],
            },
            songs={12: _song("https://genius.com/albums/Josman/Autre"), 13: _song(URL + "/")},
        )
        g = _brancher(monkeypatch, api)
        data = g.get_album_tracks_from_url(URL)
        assert data["album"] == {
            "id": 876733,
            "name": "M.A.N",
            "artist": "Josman",
            "release_date": "2022-03-18",
            "url": URL,
            "cover_art_url": "cover",
        }
        assert [(t["track_number"], t["title"]) for t in data["tracks"]] == [
            (1, "Intro"),
            (2, "POP"),
        ]
        # 2 recherches, 2 détails (10 et 11 sont d'un autre artiste : jamais demandés), album, tracks
        assert [u for u, _ in api.appels] == [
            "/search",
            "/search",
            "/songs/12",
            "/songs/13",
            "/albums/876733",
            "/albums/876733/tracks",
        ]
        # `indeterminate` : le faux `requests_get` court-circuite le capteur de
        # transport (en réel : 9 tentatives, verdict OK — mesuré). Un trou de
        # capteur se signale lui-même, on ne le maquille pas.
        assert [v.issue for v in source_usage.flush()] == [IssueKind.INDETERMINATE]

    def test_aucun_hit_ne_mene_a_l_album_est_absent(self, monkeypatch):
        api = _Api(
            recherches={"Josman": [_hit(1, "Josman")]},
            songs={1: _song("https://genius.com/albums/Josman/Autre")},
        )
        g = _brancher(monkeypatch, api)
        assert g.get_album_tracks_from_url(URL) is None
        assert (
            api.appels.count(("/songs/1", None)) == 1
        )  # un même morceau n'est détaillé qu'une fois
        assert [v.issue for v in source_usage.flush()] == [IssueKind.ABSENT]

    def test_plafond_de_details_par_recherche(self, monkeypatch):
        hits = [_hit(i, "Josman") for i in range(1, 15)]
        api = _Api(
            recherches={"Josman": hits},
            songs={i: _song("https://genius.com/albums/Josman/Autre") for i in range(1, 15)},
        )
        g = _brancher(monkeypatch, api)
        assert g.get_album_tracks_from_url(URL) is None
        assert (
            sum(1 for u, _ in api.appels if u.startswith("/songs/")) == GeniusAPI._ALBUM_MAX_DETAILS
        )

    def test_recherche_en_panne_rend_none(self, monkeypatch):
        api = _Api(
            recherches={"Josman M a n black roses lost feelings": requests.ConnectionError("x")},
            songs={},
        )
        g = _brancher(monkeypatch, api)
        assert g.get_album_tracks_from_url(URL) is None

    def test_detail_en_echec_est_saute(self, monkeypatch):
        api = _Api(
            recherches={
                "Josman M a n black roses lost feelings": [_hit(1, "Josman"), _hit(2, "Josman")]
            },
            songs={1: requests.HTTPError("500"), 2: _song(URL)},
        )
        g = _brancher(monkeypatch, api)
        assert g.get_album_tracks_from_url(URL)["album"]["id"] == 876733

    def test_tracklist_en_panne_rend_none(self, monkeypatch):
        api = _Api(
            recherches={"Josman M a n black roses lost feelings": [_hit(1, "Josman")]},
            songs={1: _song(URL)},
            tracks=requests.ConnectionError("x"),
        )
        g = _brancher(monkeypatch, api)
        assert g.get_album_tracks_from_url(URL) is None

    def test_url_invalide(self, monkeypatch):
        g = _brancher(monkeypatch, _Api({}, {}))
        assert g.get_album_tracks_from_url("https://genius.com/Josman-intro-lyrics") is None

    def test_un_album_de_plus_de_50_pistes_est_lu_en_entier(self, monkeypatch):
        """Seul `next_page` fait foi : l'import s'arrêtait à la première page."""
        api = _Api(
            recherches={"Josman M a n black roses lost feelings": [_hit(13, "Josman")]},
            songs={13: _song(URL)},
        )
        pages = {
            1: {"tracks": [{"number": 1, "song": {"id": 1, "title": "A"}}], "next_page": 2},
            2: {"tracks": [{"number": 51, "song": {"id": 2, "title": "B"}}], "next_page": None},
        }
        servir = api.__class__.__call__

        def appel(source, url, params=None, headers=None, timeout=None):
            if url.endswith("/tracks"):
                return _Reponse({"response": pages[params["page"]]})
            return servir(api, source, url, params, headers, timeout)

        g = _brancher(monkeypatch, appel)
        data = g.get_album_tracks_from_url(URL)
        assert [t["track_number"] for t in data["tracks"]] == [1, 51]
        assert len(data["pistes"]) == 2


# ── Le versement en base (`tracklists_genius.importer_album`, G9) ───────────

LUCIO, MANI, GROUPE = 10, 20, 30


def _data(signataire, pistes):
    return {
        "fiche": {
            "artist_name": "X",
            "id": 5,
            "name": "Disque",
            "primary_artist_ids": {signataire},
            "release_date": "2022-03-18",
            "release_date_for_display": "March 18, 2022",
        },
        "pistes": [
            {
                "number": n,
                "song": {
                    "id": 100 + n,
                    "title": titre,
                    "primary_artist": {"id": principal, "name": f"artiste {principal}"},
                    "featured_artists": [{"id": i} for i in invites],
                },
            }
            for n, (titre, principal, invites) in enumerate(pistes, 1)
        ],
    }


@pytest.fixture
def lucio(data_manager):
    artiste = Artist(name="Lucio Bukowski", genius_id=LUCIO)
    artiste.id = data_manager.save_artist(artiste)
    return artiste


def test_la_piste_d_un_autre_sur_son_disque_n_est_pas_un_feat(data_manager, lucio):
    """« Interlude » de Mani Deïz chez Lucio Bukowski naissait « feat »."""
    data = _data(LUCIO, [("Titre", LUCIO, []), ("Interlude", MANI, []), ("Duo", MANI, [LUCIO])])
    bilan = importer_album(data_manager, lucio, data)
    assert len(bilan.crees) == 3
    fiches = {t.title: t for t in data_manager.get_artist_tracks(lucio.id)}
    assert not fiches["Interlude"].is_featuring
    assert fiches["Interlude"].primary_artist_name == f"artiste {MANI}"
    assert fiches["Duo"].is_featuring
    # Sans date de piste, celle de l'album.
    assert str(fiches["Titre"].release_date).startswith("2022-03-18")


def test_sur_le_disque_d_un_tiers_seule_sa_participation(data_manager, lucio):
    data = _data(MANI, [("À lui", MANI, []), ("Ensemble", MANI, [LUCIO]), ("Solo", LUCIO, [])])
    bilan = importer_album(data_manager, lucio, data)
    assert [t.title for t in bilan.crees] == ["Ensemble", "Solo"]
    assert bilan.etrangeres == ["À lui"]


def test_une_piste_connue_recoit_son_rang_et_une_supprimee_ne_revient_pas(data_manager, lucio):
    connue = Track(title="Titre", artist=lucio, genius_id=101)
    data_manager.save_track(connue)
    lucio.tracks = data_manager.get_artist_tracks(lucio.id)
    data = _data(LUCIO, [("Titre", LUCIO, []), ("Jetée", LUCIO, [])])
    bilan = importer_album(data_manager, lucio, data, exclus={102})
    assert (bilan.deja_en_base, bilan.numerotes, bilan.supprimes, bilan.crees) == (1, 1, 1, [])
    (fiche,) = data_manager.get_artist_tracks(lucio.id)
    assert fiche.track_number == 1


def test_l_album_de_sa_formation_s_importe_chez_elle(data_manager, lucio, monkeypatch):
    groupe = Artist(name="Oster Lapwass", genius_id=GROUPE)
    groupe.id = data_manager.save_artist(groupe)
    relation = SimpleNamespace(kind="member_of", formation="groupe", related_name="Oster Lapwass")
    monkeypatch.setattr(data_manager, "get_artist_relations", lambda _i: [relation])
    bilan = importer_album(data_manager, lucio, _data(GROUPE, [("Titre", GROUPE, [])]))
    assert bilan.chez_la_formation == "Oster Lapwass"
    assert data_manager.get_artist_tracks(lucio.id) == []
