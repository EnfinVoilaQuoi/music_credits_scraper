"""« Rétablir » rend la fiche ET ses sœurs dans l'état exact d'avant le geste (B5)."""

import pytest

from src.enrichment.observation import Observation
from src.models import Artist, ReleaseObservation, Track
from src.models.track import TrackVideo
from src.services import revue_auto
from src.services.revue import Cas
from src.utils import photo_fiches

VIDEO = "S_3ZQM_vLQo"
URL = f"https://www.youtube.com/watch?v={VIDEO}"
SID = "6djebaYul7FKGYRdMUYBvY"


def _fiche(dm, nom, titre="Selfish", genius_id=11, **kw):
    artiste = next((a for a in dm.artistes_de_la_base() if a.name == nom), None)
    if artiste is None:
        artiste = Artist(name=nom, deezer_id=230 if nom == "Kanye West" else None)
        artiste.id = dm.save_artist(artiste)
    t = Track(title=titre, artist=artiste, genius_id=genius_id, album="Detroit Deli", **kw)
    t.id = dm.save_track(t)
    return t


@pytest.fixture
def riche(data_manager):
    """Une fiche et sa ligne sœur, avec tout ce qu'un geste peut emporter."""
    dm = data_manager
    champs = {
        "isrc": "USJAY0300431",
        "deezer_id": 4242,
        "deezer_url": "https://www.deezer.com/track/4242",
        "apple_music_id": "777",
    }
    fiche, _soeur = _fiche(dm, "Kanye West", **champs), _fiche(dm, "John Legend", **champs)
    dm.update_track_spotify_id(fiche.id, SID, source="genius_media")
    dm.record_track_videos(
        fiche.id, [TrackVideo(video_id=VIDEO, url=URL, source="genius_media", views=5_356_748)]
    )
    dm.update_track_youtube_url(fiche.id, URL, "genius_media")
    dm.upsert_observations(
        fiche.id,
        [
            Observation("isrc", "USJAY0300431", "deezer"),
            Observation("duration", 225, "youtube"),
            Observation("duration", 226, "deezer"),
            Observation("duration", 224, "apple_music"),
            Observation("duration", 224, "reccobeats"),
            Observation("bpm", 93, "reccobeats"),
            Observation("key", 2, "reccobeats"),
            Observation("spotify_streams", 194_436, "spotify_web"),
        ],
    )
    dm.record_release_observations(
        fiche.id,
        [
            ReleaseObservation(
                title="Single",
                source="deezer",
                external_release_id=86,
                external_track_id=4242,
                confidence="isrc",
            )
        ],
    )
    with dm.engine.begin() as conn:
        conn.exec_driver_sql(
            "UPDATE tracks SET spotify_daily_streams = 120, deezer_checked_at = '2026-11-01 10:00:00'"
        )
    return fiche


ECART = {
    "nature": "link_review",
    "album": {"id": 86, "title": "Single", "artist_id": 230, "artist_name": "Kanye West"},
    "piste": {"id": 4242, "title": "Selfish", "duration": 226, "isrc": "USJAY0300431"},
}
GESTES = {
    "spotify": ("duree_spotify", {"spotify_id": SID}, revue_auto._corriger_spotify),
    "deezer": ("duree_deezer", {"deezer_id": 4242}, revue_auto._delier_deezer),
    "parution": (
        "deezer_link_review",
        {"ecart": ECART, "piste_deezer": 4242},
        revue_auto._delier_deezer,
    ),
    "video": ("video_etrangere", {"video_id": VIDEO}, revue_auto._retirer_video_partagee),
    "identite": (
        "identite_derivee",
        {"isrc": "USJAY0300431", "apple_music_id": "777"},
        revue_auto._retirer_identite_derivee,
    ),
    "compteur": ("compteur_partage", {"spotify_id": SID}, revue_auto._partager_compteur),
}


@pytest.mark.parametrize("nom", GESTES)
def test_retablir_rend_l_etat_exact(data_manager, riche, nom):
    dm = data_manager
    detecteur, preuves, geste = GESTES[nom]
    if "ecart" in preuves:
        preuves = {**preuves, "ecart": {**ECART, "existing_track_id": riche.id}}
    artiste = dm.get_artist_by_name("Kanye West")
    artiste.tracks = dm.get_artist_tracks(artiste.id)
    (track,) = artiste.tracks
    ids, avant = dm.photographier_fiches([track.id])
    assert len(ids) == 2 and avant["track_videos"] and avant["release_tracks"]

    def faire(dm, track, cas):
        if geste in (revue_auto._delier_deezer, revue_auto._retirer_video_partagee):
            return geste(dm, track, cas, artiste=artiste)
        return geste(dm, track, cas)

    cas = Cas(detecteur, track.id, track.title, "test", 0, preuves, f"g11|{nom}", "decision")
    compte_rendu, annulation = revue_auto._avec_photo(dm, track, cas, faire)
    assert dm.photographier_fiches([], ids)[1] != avant
    dm.journaliser_correction(artiste.id, cas, "regle:test", compte_rendu, annulation)

    (correction,) = dm.corrections_revue(artiste.id)
    artiste.tracks = dm.get_artist_tracks(artiste.id)
    revue_auto.retablir(dm, artiste, correction)
    apres = dm.photographier_fiches([], ids)[1]
    assert photo_fiches.difference(avant, apres) == {}


def test_une_donnee_arrivee_depuis_l_emporte(data_manager, riche):
    """L'ID retiré ne chasse pas celui qu'un run a posé entre-temps, ni la
    mesure qu'une source a relue."""
    dm = data_manager
    ids, avant = dm.photographier_fiches([riche.id])
    dm.clear_track_isrc(riche.id)
    diff = photo_fiches.difference(avant, dm.photographier_fiches([], ids)[1])
    dm.fill_track_identities(riche.id, isrc="FRZ000000001")
    dm.upsert_observations(
        riche.id,
        [Observation("isrc", "FRZ000000001", "deezer"), Observation("bpm", 94, "reccobeats")],
    )
    dm.reposer_photo(diff)
    fiche = dm.get_artist_tracks(riche.artist.id)[0]
    assert fiche.isrc == "FRZ000000001"
    bpm = [
        o.value for o in dm.get_artist_observations(riche.artist.id)[riche.id] if o.field == "bpm"
    ]
    assert [int(float(b)) for b in bpm] == [94]
