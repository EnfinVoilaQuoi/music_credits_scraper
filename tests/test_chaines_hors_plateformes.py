"""Morceaux qu'une chaîne YouTube DÉCLARÉE est seule à porter (artiste sans Genius).

La cassette `chaine_yeshightek.json` porte les 27 vidéos RÉELLES de la chaîne du
label YES HIGH TECH (lues le 2026-12-19) : onze lives de Redbong de 2010, le
reste d'autres artistes du label (Fedayi Pacha, Bomborokosso).
"""

import json
from pathlib import Path
from types import SimpleNamespace as N

import pytest

from src.api import ytmusic_api, ytmusic_brut
from src.api.ytmusic_api import YTMusicAPI
from src.models.track import Track
from src.services import chaines_hors_plateformes as c
from src.utils.chaines_youtube import CATALOGUES, nature_de

CASSETTE = json.loads(
    (Path(__file__).parent / "fixtures" / "cassettes" / "chaine_yeshightek.json").read_text(
        encoding="utf-8"
    )
)
VIDEOS = CASSETTE["videos"]


class TestTitre:
    @pytest.mark.parametrize(
        "brut, tete, titre, invites, live",
        [
            (
                'RedBong feat Karlik & Kabok "Keskiiiaa" Live',
                "RedBong",
                "Keskiiiaa",
                ("Karlik & Kabok",),
                True,
            ),
            (
                'RedBong "Contre" Live feat. Requiem (Skyzominus Crew)',
                "RedBong",
                "Contre",
                ("Requiem",),
                True,
            ),
            (
                'Redbong  feat Warwick & Piloophaz (Skyzominus Crew) : "J\'ai trop un refrain..." Live',
                "Redbong",
                "J'ai trop un refrain...",
                ("Warwick & Piloophaz",),
                True,
            ),
            (
                'Redbong "Freestyle"  Live feat. Romstick, PITR, Mejah, Fisto...',
                "Redbong",
                "Freestyle",
                ("Romstick", "PITR", "Mejah", "Fisto"),
                True,
            ),
            (
                'Fedayi Pacha : "Bagdad Bahnhof" (Official Video Live)',
                "Fedayi Pacha",
                "Bagdad Bahnhof",
                (),
                True,
            ),
            ("Massive Attack - Teardrop (Official Video)", "Massive Attack", "Teardrop", (), False),
        ],
    )
    def test_formes_des_titres(self, brut, tete, titre, invites, live):
        assert c.analyser_titre(brut) == c.TitreVideo(tete, titre, invites, live)

    @pytest.mark.parametrize(
        "brut", ["Redbong feat. Mans & Romstick  Live", "Khoe Wa (live)", "", None]
    )
    def test_sans_titre_de_morceau(self, brut):
        assert c.analyser_titre(brut) is None

    def test_le_live_porte_son_descripteur(self):
        assert c.titre_de_la_fiche(c.TitreVideo("R", "Contre", live=True)) == "Contre (Live)"
        assert c.titre_de_la_fiche(c.TitreVideo("R", "Contre (Live)", live=True)) == "Contre (Live)"
        assert c.titre_de_la_fiche(c.TitreVideo("R", "Contre")) == "Contre"


class TestDeclaration:
    def test_le_label_est_un_catalogue(self):
        assert CASSETTE["channel_id"] in {i for i, _ in CATALOGUES}
        assert CASSETTE["channel_id"] in c.chaines_de("Redbong")

    def test_une_video_du_label_ne_vaut_que_si_elle_nomme_l_artiste(self):
        lui = next(v for v in VIDEOS if v["title"].startswith('RedBong "Roadtrip"'))
        autre = next(v for v in VIDEOS if v["title"].startswith("Fedayi"))
        assert nature_de("Redbong", lui) == "officielle"
        assert nature_de("Redbong", autre) is None


class TestPlan:
    def test_redbong_sur_la_chaine_du_label(self):
        """Sur les vidéos réelles : dix lives de Redbong, un sans titre de
        morceau (au compte rendu), seize vidéos d'autres artistes ignorées."""
        plan = c.planifier(VIDEOS, "Redbong", [N(title="Contre")])
        titres = [c.titre_de_la_fiche(tv) for _, tv in plan.a_creer]
        assert len(titres) == 10 and "Keskiiiaa (Live)" in titres
        assert "Contre (Live)" in titres  # le live n'est pas l'original
        assert plan.sans_morceau == ["Redbong feat. Mans & Romstick  Live"]
        assert plan.autres_artistes == 16

    def test_deja_en_base_par_la_video_ou_par_le_titre(self):
        keski = next(v for v in VIDEOS if "Keskiiiaa" in v["title"])
        plan = c.planifier(
            VIDEOS,
            "Redbong",
            [N(title="Roadtrip (Live)")],
            videos_connues={keski["video_id"]},
        )
        titres = [c.titre_de_la_fiche(tv) for _, tv in plan.a_creer]
        assert "Keskiiiaa (Live)" not in titres and "Roadtrip (Live)" not in titres
        assert plan.deja_en_base == 2

    def test_une_fiche_supprimee_ne_revient_pas(self):
        plan = c.planifier(VIDEOS, "Redbong", [], titres_supprimes={"roadtrip live"})
        assert plan.supprimees == 1

    def test_hors_format_bande_annonce_short_ou_trop_long(self):
        videos = [
            {"video_id": "a", "title": "Redbong - Teaser (Trailer)", "duration": 90},
            {"video_id": "b", "title": "Redbong - Court", "duration": 20},
            {"video_id": "c", "title": "Redbong - Concert entier", "duration": 3600},
            {"video_id": "d", "title": "Redbong - Vrai morceau", "duration": 200},
        ]
        plan = c.planifier(videos, "Redbong", [])
        assert [tv.titre for _, tv in plan.a_creer] == ["Vrai morceau"]
        assert len(plan.hors_format) == 3


class TestFiche:
    def test_lien_video_duree_et_invite_seul_credite(self):
        contre = next(v for v in VIDEOS if '"Contre"' in v["title"])
        tv = c.analyser_titre(contre["title"])
        t = c.fiche(N(name="Redbong"), contre, tv)
        assert t.title == "Contre (Live)"
        assert t.youtube_url_source == "chaine_declaree"
        assert [(v.video_id, v.source) for v in t.videos] == [
            (contre["video_id"], "chaine_declaree")
        ]
        assert (t.duration, t.observations[0].source) == (395, "youtube_officiel")
        assert [x.name for x in t.credits] == ["Requiem"]

    def test_un_duo_ou_deux_personnes_n_est_pas_credite(self):
        keski = next(v for v in VIDEOS if "Keskiiiaa" in v["title"])
        t = c.fiche(N(name="Redbong"), keski, c.analyser_titre(keski["title"]))
        assert t.credits == []


class TestCompleter:
    class _DM:
        def __init__(self, base):
            self.base, self.ecrits, self.videos = list(base), [], {}

        def get_artist_tracks(self, _aid):
            return list(self.base)

        def save_track(self, t):
            t.id = 100 + len(self.ecrits)
            self.ecrits.append(t)

        def record_pending(self, t):
            pass

        def record_track_videos(self, tid, videos):
            self.videos[tid] = videos

        def upsert_observations(self, tid, obs):
            pass

    def test_cree_relie_et_dit_les_invites_non_credites(self):
        dm = self._DM(
            [Track(id=1, title="Contre"), Track(id=2, title="Madeleine White & machoire")]
        )
        artiste = N(name="Redbong", id=7)
        bilan = c.completer(
            dm, artiste, lire_videos=lambda ch: VIDEOS, chaines=[CASSETTE["channel_id"]]
        )
        assert len(bilan.crees) == 10
        contre = next(t for t in dm.ecrits if t.title == "Contre (Live)")
        assert [r["title"] for r in contre.relationships] == ["Contre"]
        madeleine = next(t for t in dm.ecrits if t.title.startswith("Madeleine"))
        assert [r["title"] for r in madeleine.relationships] == ["Madeleine White & machoire"]
        assert len(dm.videos) == 10
        assert any("Karlik & Kabok" in x for x in bilan.invites_non_credites)

    def test_une_chaine_illisible_est_dite(self):
        bilan = c.completer(
            self._DM([]), N(name="R", id=1), lire_videos=lambda ch: None, chaines=["X"]
        )
        assert bilan.erreurs == ["chaîne X illisible"] and bilan.crees == []


class TestLecteurDeChaine:
    def _api(self, monkeypatch, reponses):
        appels = []

        def executer(requete):
            appels.append(requete)
            return reponses.pop(0)

        monkeypatch.setattr(ytmusic_brut, "executer_youtube_data", executer)
        monkeypatch.setattr(ytmusic_api, "YOUTUBE_API_KEY", "x", raising=False)
        liste = lambda **kw: kw  # noqa: E731 — la requête est ses paramètres
        monkeypatch.setattr(
            "googleapiclient.discovery.build",
            lambda *_a, **_k: N(
                channels=lambda: N(list=liste),
                playlistItems=lambda: N(list=liste),
                videos=lambda: N(list=liste),
            ),
        )
        api = YTMusicAPI.__new__(YTMusicAPI)
        api._use_yt_api = True
        api._metas_lues = {}
        return api, appels

    def test_toutes_les_pages_puis_durees_et_vues(self, monkeypatch):
        def item(vid):
            return {
                "snippet": {
                    "resourceId": {"videoId": vid},
                    "title": vid,
                    "publishedAt": "2010-09-15T00:00:00Z",
                }
            }

        api, appels = self._api(
            monkeypatch,
            [
                {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]},
                {"items": [item("a")], "nextPageToken": "p2"},
                {"items": [item("b")]},
                {
                    "items": [
                        {
                            "id": "a",
                            "statistics": {"viewCount": "5"},
                            "contentDetails": {"duration": "PT4M"},
                            "snippet": {
                                "channelTitle": "YES HIGH TECH",
                                "channelId": "UC1",
                                "title": "a",
                            },
                        }
                    ]
                },
            ],
        )
        videos = api.videos_de_la_chaine("UC1")
        assert [v["video_id"] for v in videos] == ["a", "b"]
        assert (videos[0]["duration"], videos[0]["views"], videos[0]["published"]) == (
            240,
            5,
            "2010-09-15",
        )
        assert appels[2]["pageToken"] == "p2"

    def test_chaine_introuvable(self, monkeypatch):
        api, _ = self._api(monkeypatch, [{"items": []}])
        assert api.videos_de_la_chaine("UC0") is None
