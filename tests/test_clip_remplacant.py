"""Un clip au lien mort se fait chercher une remplaçante (demande utilisateur
2026-12-25). Le lien mort est retiré par règle (`regle:video_morte`) ; rien ne cherchait
la nouvelle mise en ligne. Cas de l'échantillon du même jour : Scred Connexion « Vieux
avant l'âge », clip officiel à 2,8 M de vues absent de la base."""

import json
from types import SimpleNamespace

import pytest

import src.utils.update_ytmusic as mod
import src.youtube.youtube_searcher as ys
from src.models import TrackVideo
from tests.aides_ytm import constats  # noqa: F401
from tests.test_ytmusic_somme_videos import _ARTIST, FakeAPI, FakeDM, _track

OMV, FAN = "MUSIC_VIDEO_TYPE_OMV", "MUSIC_VIDEO_TYPE_UGC"
MORT = "liendisparu"


def _resultat(vid, titre, artiste="Isha", nature=OMV):
    return {"videoId": vid, "title": titre, "artists": [{"name": artiste}], "videoType": nature}


@pytest.fixture
def youtube(monkeypatch):
    """Une recherche YouTube Music en mémoire : `poser(résultats)`, `.requetes`."""
    monkeypatch.setattr(mod.corrections_fiches, "videos_mortes_retirees", lambda t: {MORT})
    monkeypatch.setattr(mod.corrections_fiches, "videos_refusees", lambda t: {MORT})
    faux = SimpleNamespace(requetes=[], resultats=[])

    class _Client:
        def search(self, requete, filter=None, limit=None):
            if filter != "videos":
                return []
            faux.requetes.append(requete)
            if isinstance(faux.resultats, Exception):
                raise faux.resultats
            return faux.resultats

    def _init(self):
        self.ytmusic, self.ytmusic_available = _Client(), True
        self._get_cached_result = lambda _cle: None
        self._cache_result = lambda *_a: None
        self._search_with_requests_fallback = lambda *_a: []

    monkeypatch.setattr(ys.YouTubeSearcher, "__init__", _init)
    return faux


def _lancer(vues, streams=2_000_000, videos=(), titre="Magot", **kw):
    fiche = _track(1, titre, spotify_streams=streams, videos=list(videos))
    dm = FakeDM([fiche])
    ecrites = []
    enregistrer = dm.record_track_videos
    dm.record_track_videos = lambda tid, v: ecrites.extend(v) or enregistrer(tid, v)
    bilan = mod.update_ytmusic_streams(_ARTIST, dm, api=FakeAPI(raw_tracks=[], vues=vues, **kw))
    return bilan, dm, ecrites


def test_le_clip_remis_en_ligne_compte_ses_vues(youtube):
    youtube.resultats = [_resultat("nouveauclip", "Magot")]
    bilan, dm, ecrites = _lancer({"nouveauclip": 2_800_000})
    (clip,) = ecrites
    assert (clip.video_id, clip.source, clip.kind) == ("nouveauclip", "search_auto", "clip")
    assert clip.recherche == {"titre": "Magot", "artistes": ["Isha"], "album": None, "clip": True}
    assert dm.totaux() == {1: 2_800_000}
    assert bilan["clips_remplaces"] == [("Magot", "nouveauclip")]


def test_sa_duree_n_est_jamais_celle_du_morceau(youtube):
    """Un clip a son montage, même quand son titre ne dit pas « Clip officiel »."""
    youtube.resultats = [_resultat("nouveauclip", "Magot")]
    details = {"nouveauclip": {"duration": 500, "channel": "Isha", "title": "Isha - Magot"}}
    _, dm, _ = _lancer({"nouveauclip": 10}, details=details)
    assert dm.durees == []


@pytest.mark.parametrize(
    "resultat",
    [
        _resultat("copiedefan1", "Isha - Magot (Reupload)", "Clip Introuvable", FAN),
        _resultat("autremorcea", "Journal perso II"),
        _resultat(MORT, "Magot"),
    ],
    ids=["copie de fan", "autre morceau", "vidéo refusée"],
)
def test_ce_qui_n_est_pas_le_clip_officiel_ne_se_pose_pas(youtube, resultat):
    youtube.resultats = [resultat]
    bilan, dm, ecrites = _lancer({resultat["videoId"]: 99})
    assert ecrites == [] and bilan["clips_remplaces"] == []


def test_une_recherche_tous_les_six_mois(youtube, constats):  # noqa: F811
    youtube.resultats = [_resultat("autremorcea", "Journal perso II")]
    _lancer({})
    _lancer({})
    assert len(youtube.requetes) == 1
    assert mod.RECHERCHE_CLIP_FAITE in constats.poses[1]


@pytest.mark.parametrize("silence", [[], json.JSONDecodeError("vide", "", 0)])
def test_un_silence_n_est_pas_une_absence(youtube, constats, silence):  # noqa: F811
    youtube.resultats = silence
    _lancer({})
    assert mod.RECHERCHE_CLIP_FAITE not in constats.poses.get(1, set())


def test_qui_se_cherche(youtube, monkeypatch):
    fiche = _track(1, "Magot", spotify_streams=2_000_000)
    assert mod.clip_a_remplacer(fiche, False)
    assert not mod.clip_a_remplacer(fiche, True)
    fiche.videos = [TrackVideo(video_id="vivantvivan", kind="clip", source="genius_media")]
    assert not mod.clip_a_remplacer(fiche, False)
    # Le relevé des vues redonne sa nature à la vidéo d'après son titre.
    fiche.videos = [TrackVideo(video_id="trouve", kind="unknown", recherche={"clip": True})]
    assert not mod.clip_a_remplacer(fiche, False)
    assert not mod.clip_a_remplacer(_track(2, "Peu", spotify_streams=999_999), False)
    monkeypatch.setattr(mod.corrections_fiches, "videos_mortes_retirees", lambda t: set())
    assert not mod.clip_a_remplacer(_track(3, "Sans lien mort", spotify_streams=9**8), False)


def test_la_base_garde_que_c_est_un_clip():
    from src.utils.depot.commun import _recherche_en_json
    from src.utils.track_mapper import recherche_de_ligne

    faits = {"titre": "Magot", "artistes": ["Isha"], "album": None, "clip": True}
    assert recherche_de_ligne(_recherche_en_json(faits)) == faits
    assert "clip" not in recherche_de_ligne(_recherche_en_json({"titre": "Magot"}))


def test_un_lien_mort_se_reconnait_a_son_refus(data_manager):
    from src.models import Artist, Track
    from src.utils import corrections_fiches as cf

    artiste = Artist(name="Isha")
    artiste.id = data_manager.save_artist(artiste)
    t = Track(title="Magot", artist=artiste, genius_id=7)
    t.id = data_manager.save_track(t)
    cf.memoriser_video_refusee(t, "rejeteemain")
    assert cf.videos_mortes_retirees(t) == set()
    cf.memoriser_video_refusee(t, MORT, origine=cf.ORIGINE_VIDEO_MORTE)
    assert cf.videos_mortes_retirees(t) == {MORT}
