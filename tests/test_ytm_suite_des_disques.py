"""La liste ENTIÈRE des disques d'un canal YouTube Music (E4, 2026-12-23).

La page artiste n'en montre que dix par rayon : 108 canaux sur 149 en ont
d'autres, dont les fiches passaient par la recherche par titre.
"""

import json
from types import SimpleNamespace

import pytest
import requests

from src.api.ytmusic_api import YTMusicAPI
from src.config import settings
from src.utils import ytm_disques
from src.utils.update_ytmusic import update_ytmusic_streams
from src.utils.ytm_disques import CacheDesDisques, piste_concorde
from tests.aides_ytm import constats  # noqa: F401 — fixture autouse
from tests.test_ytmusic_identity_gate import FakeAPI, FakeDM, _raw, _track


class _YT:
    """ytmusicapi : une page artiste, et ses rayons (ou l'erreur de l'un d'eux)."""

    def __init__(self, page, rayons=None):
        self.page, self.rayons, self.demandes = page, rayons or {}, []

    def get_artist(self, _cid):
        return self.page

    def get_artist_albums(self, browse_id, params, limit=100):
        self.demandes.append((browse_id, params, limit))
        rayon = self.rayons[browse_id]
        if isinstance(rayon, Exception):
            raise rayon
        return rayon


def _api(yt):
    api = YTMusicAPI.__new__(YTMusicAPI)
    api.yt = yt
    return api


def _disque(bid):
    return {"title": bid, "browseId": bid}


_PAGE = {
    "name": "X",
    "albums": {"results": [_disque("A1")], "browseId": "MPAD1", "params": "p1"},
    "singles": {"results": [_disque("S1")], "browseId": "MPAD2", "params": "p2"},
}


class TestSuiteDesDisques:
    def test_les_rayons_entiers_sans_ce_que_la_page_montre(self):
        yt = _YT(
            _PAGE,
            {"MPAD1": [_disque("A1"), _disque("A2")], "MPAD2": [_disque("S1"), _disque("A2")]},
        )
        api = _api(yt)
        suite, complet = api.suite_des_disques(api.get_artist_info("UC"))
        assert ([d["browseId"] for d in suite], complet) == (["A2"], True)
        # Sans limite : la valeur par défaut d'ytmusicapi coupe à 100.
        assert yt.demandes == [("MPAD1", "p1", None), ("MPAD2", "p2", None)]

    def test_un_rayon_sans_suite_ne_se_demande_pas(self):
        """`params` est None quand la page montre déjà tout."""
        page = {"albums": {"results": [_disque("A1")], "browseId": None, "params": None}}
        yt = _YT(page)
        assert _api(yt).suite_des_disques(_api(yt).get_artist_info("UC")) == ([], True)
        assert yt.demandes == []

    @pytest.mark.parametrize(
        "erreur", [json.JSONDecodeError("vide", "", 0), requests.RequestException("coupé")]
    )
    def test_un_rayon_muet_n_efface_pas_l_autre_et_se_dit(self, erreur):
        api = _api(_YT(_PAGE, {"MPAD1": erreur, "MPAD2": [_disque("S2")]}))
        suite, complet = api.suite_des_disques(api.get_artist_info("UC"))
        assert ([d["browseId"] for d in suite], complet) == (["S2"], False)


class TestCache:
    def test_un_disque_garde_se_relit_apres_le_delai(self, monkeypatch):
        cache = CacheDesDisques()
        cache.garder("B1", _pistes(["Un"], 200))
        cache.enregistrer()
        assert CacheDesDisques().pistes("B1") == _pistes(["Un"], 200)
        futur = ytm_disques.time.time() + (settings.ytm_disque_relecture_jours + 1) * 86400
        monkeypatch.setattr(ytm_disques.time, "time", lambda: futur)
        assert CacheDesDisques().pistes("B1") is None

    def test_un_disque_vide_ou_sans_video_ne_se_garde_pas(self):
        cache = CacheDesDisques()
        cache.garder("B1", [])
        cache.garder("B2", [{"title": "T", "video_id": None, "views_str": None}])
        assert cache.pistes("B1") is None and cache.pistes("B2") is None


class TestPisteConcorde:
    """Des cas réels de la simulation sur les 149 canaux."""

    @pytest.mark.parametrize(
        ("titre", "album", "durees", "disque", "duree", "attendu"),
        [
            ("Practice", "Take Care", {"deezer": 238}, "Take Care (Deluxe Version)", 238, True),
            ("LAX Files", "LAX", {"deezer": 239}, "LAX (iTunes Edited)", 240, True),
            ("Player’s Ball", "Southern", {"deezer": 261}, "Big Boi & Dre Present", 264, True),
            # Une AUTRE source que celle qui a gagné l'arbitrage suffit.
            ("Titre", "Disque", {"deezer": 300, "spotify_web": 200}, "Best Of", 201, True),
            # Même durée, mais le disque est ralenti, ou en public.
            (
                "Exclusively",
                "Untold Story",
                {"a": 403},
                "Untold Story (Chopped & Screwed Ex)",
                403,
                False,
            ),
            ("Today", "Whitey Ford", {"a": 346}, "Live At Open Air Gampel (2004)", 347, False),
            ("Rap de tess", "La mélodie des briques", {"a": 217}, "Best of Vol. 2", 138, False),
            # Une version sur un disque de la même famille reste servie.
            (
                "Boxe avec les mots (Live)",
                "Live",
                {"a": 250},
                "Boxe avec les mots (Live)",
                251,
                True,
            ),
            # Sans durée à comparer, il faut le disque.
            ("Titre", "Disque", {}, "Disque", 180, True),
            ("Titre", "Disque", {}, "Best Of", 180, False),
            ("Titre", "Disque", {"a": 180}, "Best Of", None, False),
        ],
    )
    def test_cas_reels(self, titre, album, durees, disque, duree, attendu):
        fiche = SimpleNamespace(
            title=titre,
            album=album,
            duration=next(iter(durees.values()), None),
            durations_observees=durees,
        )
        assert piste_concorde(disque, duree, fiche) is attendu


class _APISuite(FakeAPI):
    def __init__(self, *a, suite=(), **k):
        super().__init__(*a, **k)
        self.suite, self.suites_lues, self.lus = list(suite), 0, []

    def get_artist_info(self, cid):
        return {**super().get_artist_info(cid), "suites": [("MPAD", "p")]}

    def suite_des_disques(self, info):
        self.suites_lues += 1
        return self.suite, True

    def get_album_tracks_raw(self, browse_id):
        self.lus.append(browse_id)
        return super().get_album_tracks_raw(browse_id)


def _artiste():
    return SimpleNamespace(id=1, name="X")


def _pistes(titres, duree):
    return [{**p, "duree": duree} for p in _raw(titres)]


def test_un_disque_de_la_suite_donne_sa_video_et_ne_se_relit_pas():
    """« Deux », d'une autre durée sur la suite, n'en prend pas la vidéo."""
    pistes = {"B1": _raw(["Un"]), "B2": _pistes(["Trois"], 201) + _pistes(["Deux"], 90)}
    fiches = [_track(1, "Un"), _track(2, "Deux"), _track(3, "Trois")]
    for f in fiches:
        f.duration = 200
    for attendus in (["B1", "B2"], ["B1"]):  # le second run relit la page, pas la suite
        api = _APISuite({"UC": [_disque("B1")]}, pistes, suite=[_disque("B2")])
        bilan = update_ytmusic_streams(_artiste(), FakeDM(fiches, ("UC", "manual")), api=api)
        assert api.lus == attendus
        assert bilan["matched"] == 2 and bilan["disques_de_la_suite"] == 1


def test_un_canal_refuse_ne_lit_pas_sa_suite():
    api = _APISuite({"UC": [_disque("B1")]}, {"B1": _raw(["Autre"])}, suite=[_disque("B2")])
    bilan = update_ytmusic_streams(
        _artiste(), FakeDM([_track(1, "Un")], ("UC", "inferred")), api=api
    )
    assert bilan["identity"]["status"] == "aborted" and api.suites_lues == 0


@pytest.mark.parametrize(("source", "matched"), [("manual", 1), ("genius_media", 2)])
def test_la_suite_ne_prend_pas_une_video_posee_a_la_main(source, matched):
    """« Pursuit of Happiness (Steve Aoki Remix) » : le canal donnait la vidéo choisie
    par l'humain à la fiche jumelle, et la règle « autre version » la lui retirait."""
    choisie = SimpleNamespace(
        video_id="v_Deux",
        source=source,
        channel=None,
        channel_id=None,
        title=None,
        recherche=None,
        url=None,
        views=None,
        duration=None,
    )
    fiches = [_track(1, "Un"), _track(2, "Deux"), _track(3, "Trois", videos=[choisie])]
    for f in fiches:
        f.duration = 200
    api = _APISuite(
        {"UC": [_disque("B1")]},
        {"B1": _raw(["Un"]), "B2": _pistes(["Deux"], 200)},
        suite=[_disque("B2")],
    )
    bilan = update_ytmusic_streams(_artiste(), FakeDM(fiches, ("UC", "manual")), api=api)
    assert bilan["matched"] == matched


@pytest.mark.parametrize(("disque", "matched"), [("The Life Acoustic", 0), ("Best Of", 1)])
def test_la_page_artiste_ne_melange_pas_les_versions(disque, matched):
    """Everlast : les prises de *The Life Acoustic* comptaient dans les fiches studio."""
    fiche = _track(1, "Weakness", album="Love, War")
    api = _APISuite({"UC": [{"title": disque, "browseId": "B1"}]}, {"B1": _raw(["Weakness"])})
    bilan = update_ytmusic_streams(_artiste(), FakeDM([fiche], ("UC", "manual")), api=api)
    assert bilan["matched"] == matched
