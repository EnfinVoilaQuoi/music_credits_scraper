"""Chantier « Media » : tests de media_enricher.apply_images — sans réseau.

download_image est remplacé par un faux qui ÉCRIT réellement un fichier (pour
que l'idempotence par existence de fichier soit exercée), les clients Deezer/
Genius sont des fakes, et time.sleep est neutralisé.
"""

from pathlib import Path

import pytest

import src.utils.image_downloader as idl
import src.utils.media_enricher as me
from src.models import Artist, Track
from tests.aide_invites import feats


# ── Fakes ────────────────────────────────────────────────────────────────────
class FakeDeezer:
    def __init__(
        self,
        artist_pic="http://cdn/artist.jpg",
        track_cover="http://cdn/cover.jpg",
        contributeurs=None,
        profils=None,
    ):
        self.artist_pic = artist_pic
        self.track_cover = track_cover
        self.contributeurs = contributeurs or {}
        self.profils = profils or {}
        self.echecs = 0  # comme `DeezerAPI` : les requêtes sans réponse
        self.search_artist_calls = []
        self.search_track_calls = []
        self.track_calls = []
        self.artist_calls = []

    def search_artist(self, name):
        self.search_artist_calls.append(name)
        return {"id": 1, "picture_xl": self.artist_pic} if self.artist_pic else None

    def get_track_by_id(self, track_id):
        self.track_calls.append(track_id)
        contributeurs = self.contributeurs.get(track_id)
        return {"id": track_id, "contributors": contributeurs} if contributeurs else None

    def get_artist(self, artist_id):
        self.artist_calls.append(artist_id)
        return self.profils.get(artist_id)

    def search_track(self, artist, title, strict=False):
        self.search_track_calls.append((artist, title))
        return {"album": {"cover_xl": self.track_cover}} if self.track_cover else None

    def extract_enrichment_data(self, track_data):
        album = track_data.get("album") or {}
        return {"deezer_cover_xl": album.get("cover_xl"), "deezer_picture": None}


class FakeGenius:
    def __init__(self, artist_image="http://genius/artist.jpg"):
        self.artist_image = artist_image
        self.calls = []

    def get_artist_image(self, genius_id):
        self.calls.append(genius_id)
        return self.artist_image


def _fake_download(url, dest, *, timeout=15):
    """Écrit un fichier .jpg réel à `dest` et le renvoie ; None si url falsy."""
    if not url:
        return None
    final = Path(dest).with_suffix(".jpg")
    final.parent.mkdir(parents=True, exist_ok=True)
    final.write_bytes(b"img")
    return final


@pytest.fixture
def media_env(tmp_path, monkeypatch):
    """Redirige IMAGES_DIR + sous-dossiers vers tmp, neutralise sleep + download."""
    images = tmp_path / "images"
    monkeypatch.setattr(me, "IMAGES_DIR", images)
    monkeypatch.setattr(idl, "ARTIST_IMAGES_DIR", images / "artistes")
    monkeypatch.setattr(idl, "COVER_IMAGES_DIR", images / "covers")
    monkeypatch.setattr(idl, "VIGNETTE_IMAGES_DIR", images / "vignettes")
    monkeypatch.setattr(me, "download_image", _fake_download)
    monkeypatch.setattr(me.time, "sleep", lambda *a, **k: None)
    return images


def _artist(**kw):
    return Artist(id=1, name=kw.pop("name", "Jul"), **kw)


# Attrs routés vers le sous-objet track.media (Phase 5) par le helper _track.
_MEDIA_ATTRS = {
    "artwork_url",
    "cover_path",
    "yt_thumbnail_path",
    "youtube_video_kind",
    "youtube_video_views",
    "youtube_video_views_updated",
}


def _contributeur(deezer_id, name, picture=None):
    return {"id": deezer_id, "name": name, "picture_xl": picture or f"http://cdn/{deezer_id}.jpg"}


def _track(title, artist, **kw):
    t = Track(id=kw.pop("id", None), title=title, artist=artist)
    for k, v in kw.items():
        setattr(t.media if k in _MEDIA_ATTRS else t, k, v)
    return t


def _apply(artist, tracks, deezer=None, genius=None, **kw):
    return me.apply_images(artist, tracks, deezer=deezer, genius=genius, **kw)


# ── 1. Photo de l'artiste ────────────────────────────────────────────────────
def _deezer_de_jul(photo="http://cdn/jul.jpg"):
    return FakeDeezer(profils={7: {"id": 7, "picture_xl": photo}})


def test_artist_photo_telechargee(media_env):
    artist = _artist(deezer_id=7)
    report = _apply(artist, [], deezer=_deezer_de_jul())
    assert artist.image_path == "artistes/Jul.jpg"
    assert (media_env / "artistes" / "Jul.jpg").exists()
    assert report.downloaded["artist"] == 1


def test_artist_photo_idempotente(media_env):
    artist = _artist(deezer_id=7)
    _apply(artist, [], deezer=_deezer_de_jul())
    r2 = _apply(artist, [], deezer=_deezer_de_jul())
    assert r2.skipped["artist"] == 1
    assert r2.downloaded["artist"] == 0


def test_artist_photo_force_retelecharge(media_env):
    artist = _artist(deezer_id=7)
    _apply(artist, [], deezer=_deezer_de_jul())
    r2 = _apply(artist, [], deezer=_deezer_de_jul(), force=True)
    assert r2.downloaded["artist"] == 1
    assert r2.skipped["artist"] == 0


def test_artist_photo_fallback_genius(media_env):
    artist = _artist(genius_id=999)
    deezer = FakeDeezer(artist_pic=None)  # Deezer ne trouve pas de photo
    genius = FakeGenius(artist_image="http://genius/jul.jpg")
    report = _apply(artist, [], deezer=deezer, genius=genius)
    assert genius.calls == [999]
    assert artist.image_path == "artistes/Jul.jpg"
    assert report.downloaded["artist"] == 1


def test_artist_photo_fallback_genius_quand_deezer_ne_sert_que_sa_silhouette(
    media_env, monkeypatch
):
    """Deezer rend une URL, mais c'est sa silhouette par défaut (refusée par
    `download_image`) : Genius est essayé (Freeze Corleone, Népal, Sadek)."""

    def download(url, dest, *, timeout=15):
        return None if url == "http://cdn/silhouette.jpg" else _fake_download(url, dest)

    monkeypatch.setattr(me, "download_image", download)
    artist = _artist(genius_id=999, deezer_id=7)
    genius = FakeGenius(artist_image="http://genius/jul.jpg")
    report = _apply(artist, [], deezer=_deezer_de_jul("http://cdn/silhouette.jpg"), genius=genius)
    assert genius.calls == [999]
    assert artist.image_path == "artistes/Jul.jpg"
    assert report.downloaded["artist"] == 1


def test_artist_photo_echec_si_aucune_source(media_env):
    artist = _artist(genius_id=None)
    report = _apply(artist, [], deezer=FakeDeezer(artist_pic=None), genius=None)
    assert artist.image_path is None
    assert report.failed["artist"] == 1


# ── 2. Photos des feats ──────────────────────────────────────────────────────
def test_feat_photos_dedupliquees(media_env):
    artist = _artist()
    tracks = [
        _track("A", artist, credits=feats("Alpha, Beta"), deezer_id=1),
        _track("B", artist, credits=feats("Beta, Gamma"), deezer_id=2),
    ]
    deezer = FakeDeezer(
        contributeurs={
            1: [_contributeur(11, "Alpha"), _contributeur(12, "Beta")],
            2: [_contributeur(12, "Beta"), _contributeur(13, "Gamma")],
        }
    )
    report = _apply(artist, tracks, deezer=deezer)
    # Alpha, Beta, Gamma → 3 fichiers (Beta dédupliqué)
    assert report.downloaded["feat"] == 3
    assert sorted(deezer.track_calls) == [1, 2]  # chaque piste lue une fois
    for name in ("Alpha", "Beta", "Gamma"):
        assert (media_env / "artistes" / f"{name}.jpg").exists()


# ── 3. Covers d'albums (groupées) ────────────────────────────────────────────
def test_cover_album_posee_sur_tous_les_morceaux(media_env):
    artist = _artist()
    tracks = [
        _track("T1", artist, album="Feu"),
        _track("T2", artist, album="Feu"),
    ]
    report = _apply(artist, tracks, deezer=FakeDeezer())
    assert report.downloaded["cover"] == 1  # UN seul download pour l'album
    assert tracks[0].media.cover_path == "covers/Jul - Feu.jpg"
    assert tracks[1].media.cover_path == "covers/Jul - Feu.jpg"


def test_cover_album_fallback_genius_transitoire(media_env):
    artist = _artist()
    t = _track("T1", artist, album="Feu")
    t.album_cover_url = "http://genius/album.jpg"  # transitoire posé par genius_api
    deezer = FakeDeezer(track_cover=None)  # Deezer ne trouve pas
    report = _apply(artist, [t], deezer=deezer)
    assert report.downloaded["cover"] == 1
    assert t.media.cover_path == "covers/Jul - Feu.jpg"


# ── 4. Covers de singles ─────────────────────────────────────────────────────
def test_cover_single_prefere_artwork_url(media_env):
    artist = _artist()
    t = _track("Solo", artist, artwork_url="http://genius/solo.jpg")
    deezer = FakeDeezer()
    report = _apply(artist, [t], deezer=deezer)
    assert t.media.cover_path == "covers/Jul - Solo.jpg"
    assert report.downloaded["cover"] == 1
    # artwork_url suffisant → pas de recherche Deezer pour ce single
    assert ("Jul", "Solo") not in deezer.search_track_calls


# ── 5. Covers des samples ────────────────────────────────────────────────────
def test_sample_cover_sur_disque_jamais_dans_la_relation(media_env):
    """La pochette d'un sample va sur disque, à un chemin DÉRIVABLE de la
    relation ; l'écrire dans la relation d'UNE ligne faisait diverger les
    lignes sœurs (2026-10-19)."""
    from src.utils.image_downloader import cover_image_path, existing_image

    artist = _artist()
    t = _track("Morceau", artist)
    t.relationships = [
        {"type": "samples", "artist": "James Brown", "title": "Funky Drummer", "url": "u"},
        {"type": "sampled_in", "artist": "X", "title": "Y"},  # aval : ignoré
    ]
    avant = [dict(r) for r in t.relationships]
    report = _apply(artist, [t], deezer=FakeDeezer())
    assert report.downloaded["sample"] == 1
    assert existing_image(cover_image_path("James Brown", "Funky Drummer"))
    assert t.relationships == avant


# ── 6. Vignettes YouTube ─────────────────────────────────────────────────────
def test_vignette_pour_show_exotic(media_env):
    artist = _artist()
    t = _track("Grünt #52", artist, youtube_url="https://youtu.be/dQw4w9WgXcQ")
    report = _apply(artist, [t], deezer=FakeDeezer())
    assert t.media.yt_thumbnail_path == "vignettes/dQw4w9WgXcQ.jpg"
    assert report.downloaded["vignette"] == 1


def test_pas_de_vignette_pour_morceau_album(media_env):
    artist = _artist()
    t = _track("Titre normal", artist, album="Album", youtube_url="https://youtu.be/dQw4w9WgXcQ")
    report = _apply(artist, [t], deezer=FakeDeezer())
    assert t.media.yt_thumbnail_path is None
    assert report.downloaded["vignette"] == 0


def test_vignette_maxres_404_bascule_hqdefault(media_env, monkeypatch):
    # maxresdefault échoue (None) → hqdefault réussit.
    def only_hq(url, dest, *, timeout=15):
        if "maxresdefault" in url:
            return None
        return _fake_download(url, dest)

    monkeypatch.setattr(me, "download_image", only_hq)
    artist = _artist()
    t = _track("Freestyle", artist, youtube_url="https://youtu.be/dQw4w9WgXcQ")
    report = _apply(artist, [t], deezer=FakeDeezer())
    assert report.downloaded["vignette"] == 1
    assert t.media.yt_thumbnail_path == "vignettes/dQw4w9WgXcQ.jpg"


# ── should_stop ──────────────────────────────────────────────────────────────
def test_should_stop_interrompt_tout(media_env):
    artist = _artist()
    tracks = [_track("A", artist, credits=feats("Alpha"))]
    report = _apply(artist, tracks, deezer=FakeDeezer(), should_stop=lambda: True)
    assert artist.image_path is None
    assert report.total_downloaded() == 0


def test_summary_ne_leve_pas(media_env):
    report = _apply(_artist(), [], deezer=FakeDeezer())
    assert isinstance(report.summary(), str)
