"""Le run YouTube Music : lire, décider, écrire (2026-12-24)."""

from types import SimpleNamespace

import src.utils.update_ytmusic as mod
from src.models import TrackVideo


def _fiche(idx, titre, videos=()):
    return SimpleNamespace(
        id=idx,
        genius_id=None,
        artist=SimpleNamespace(name="Isha"),
        title=titre,
        album="Alb",
        duration=None,
        durations_observees={"youtube": 200},
        spotify_id=None,
        deezer_id=None,
        is_featuring=False,
        primary_artist_name=None,
        featured_artists_list=[],
        get_music_credits=list,
        youtube_url=None,
        youtube_url_source=None,
        videos=list(videos),
    )


def test_decider_n_ecrit_rien():
    """`dm=None` : la moindre écriture lèverait. Tout est décidé avant la première."""
    lien = TrackVideo(video_id="RECHERCHE01", source="search_auto")
    run = mod.RunYtm(
        SimpleNamespace(id=1, name="Isha"),
        dm=None,
        api=None,
        fiches=[_fiche(1, "Magot"), _fiche(2, "Déluge", [lien]), _fiche(3, "Seule")],
    )
    run.vues = {1: {"RECHERCHE01": 90}, 2: {"RECHERCHE01": 90, "CANAL000002": 40}}
    run.videos = {
        1: {"RECHERCHE01": TrackVideo(video_id="RECHERCHE01", source="ytm_album", views=90)},
        2: {"RECHERCHE01": lien, "CANAL000002": TrackVideo(video_id="CANAL000002", views=None)},
    }
    decisions = mod._decider(run)
    # Le canal la donne à « Magot » : elle quitte la fiche qui l'avait trouvée.
    assert decisions.rendues == [(2, "RECHERCHE01")]
    assert decisions.compteurs == [(1, {}, False), (2, {"CANAL000002": 40}, False)]
    # Sans vidéo, « Seule » n'a plus de quoi tenir sa durée YouTube.
    assert (3, None, True) in decisions.durees
