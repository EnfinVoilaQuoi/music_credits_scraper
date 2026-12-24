"""Couche 2e de l'étape Identité : parutions hors plateformes d'un artiste À page
Genius (décision utilisateur 2026-12-19)."""

from datetime import datetime, timedelta
from types import SimpleNamespace as N

import pytest

from src import config
from src.models.artist import Artist
from src.models.track import Track
from src.services import discographie, identite, parutions_hors_plateformes
from src.services.runtime import Hooks
from src.utils import lectures_hors_plateformes as lectures
from src.utils.deleted_tracks_manager import DeletedTracksManager

PREMIERE_FAZE = {
    "id": "mb-1996",
    "title": "Première Faze",
    "status": "Official",
    "date": "1996",
    "release-group": {"primary-type": "Album", "secondary-types": []},
    "artist-credit": [{"name": "Hocus Pocus"}],
    "media": [
        {
            "position": 1,
            "format": "CD",
            "tracks": [
                {"id": f"t{i}", "position": i, "title": t, "recording": {"title": t}}
                for i, t in enumerate(("Intro", "Karma", "Supprimée"), 1)
            ],
        }
    ],
}


class _MusicBrainz:
    lectures = 0

    def artiste_par_lien(self, url):
        return "mbid"

    def parutions_de_l_artiste(self, mbid):
        type(self).lectures += 1
        return [PREMIERE_FAZE]


@pytest.fixture
def hocus(data_manager, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(_MusicBrainz, "lectures", 0)
    monkeypatch.setattr(
        discographie, "clients_hors_plateformes", lambda artist: (_MusicBrainz(), None)
    )
    artist = Artist(name="Hocus Pocus", genius_id=151, spotify_id="1D5DI6S5zIiGPBf1IAuAJh")
    artist.id = data_manager.save_artist(artist)
    connue = Track(title="Intro", artist=artist)
    connue.album = "73 Touches"
    data_manager.save_track(connue)
    monkeypatch.setattr("src.utils.deleted_tracks_manager.DATA_DIR", tmp_path)
    deleted = DeletedTracksManager()
    deleted.add_deleted("Hocus Pocus", 777, "Supprimée")
    return N(data_manager=data_manager, deleted=deleted), artist


def _lancer(hocus, **k):
    rt, artist = hocus
    return identite.completer_hors_plateformes(rt, artist, identite.OptionsIdentite(**k), Hooks())


def test_le_disque_absent_entre_sans_ecraser_l_intro_d_un_autre(hocus):
    """Deux « Intro » sans page Genius ne peuvent pas porter le même titre."""
    rt, artist = hocus
    _lancer(hocus)
    fiches = {t.title: t.album for t in rt.data_manager.get_artist_tracks(artist.id)}
    assert fiches == {
        "Intro": "73 Touches",
        "Intro (Première Faze)": "Première Faze",
        "Karma": "Première Faze",
    }


def test_une_fiche_a_page_genius_au_meme_titre_n_est_pas_ecrasee(hocus):
    """Sans page Genius, `save_track` retombe sur la fiche au même titre, même
    quand elle a sa page (l'« Outro » de Paco, 2026-12-21)."""
    rt, artist = hocus
    dm = rt.data_manager
    avec_page = Track(title="Outro", artist=artist, genius_id=42, album="73 Touches")
    dm.save_track(avec_page)
    disque = {**PREMIERE_FAZE, "media": [{**PREMIERE_FAZE["media"][0]}]}
    piste = {"id": "t9", "position": 9, "title": "Outro", "recording": {"title": "Outro"}}
    disque["media"][0]["tracks"] = [piste]
    mb = N(artiste_par_lien=lambda _: "mbid", parutions_de_l_artiste=lambda _: [disque])
    parutions_hors_plateformes.completer(dm, artist, musicbrainz=mb)
    fiches = {t.title: (t.album, t.genius_id) for t in dm.get_artist_tracks(artist.id)}
    assert fiches["Outro"] == ("73 Touches", 42)
    assert fiches["Outro (Première Faze)"] == ("Première Faze", None)


def test_un_second_passage_ne_relit_ni_ne_cree_rien(hocus):
    rt, artist = hocus
    _lancer(hocus)
    assert _lancer(hocus) is None and _MusicBrainz.lectures == 1
    assert _lancer(hocus, force=True).crees == [] and _MusicBrainz.lectures == 2
    assert len(rt.data_manager.get_artist_tracks(artist.id)) == 3


def test_un_run_cible_ou_un_artiste_sans_genius_ne_lit_rien(hocus):
    _, artist = hocus
    assert _lancer(hocus, track_ids=frozenset({1})) is None
    artist.genius_id = None  # sa discographie lit déjà ces parutions
    assert _lancer(hocus) is None and _MusicBrainz.lectures == 0


def test_une_source_illisible_se_relit_au_run_suivant(hocus, monkeypatch):
    def en_panne(self, mbid):
        raise RuntimeError("503")

    monkeypatch.setattr(_MusicBrainz, "parutions_de_l_artiste", en_panne)
    assert _lancer(hocus).erreurs and lectures.a_relire("Hocus Pocus")


def test_le_registre_expire_et_ne_reecrit_pas_un_fichier_illisible(hocus, tmp_path):
    lectures.noter("A")
    assert not lectures.a_relire("A")
    assert lectures.a_relire("A", datetime.now() + timedelta(days=31))
    fichier = tmp_path / "lectures_hors_plateformes.json"
    fichier.write_text("{cassé", encoding="utf-8")
    lectures.noter("B")
    assert fichier.read_text(encoding="utf-8") == "{cassé"


def test_une_piste_qui_attend_au_panneau_ne_se_cree_pas_a_cote(hocus):
    """Run sans Deezer : l'écart signalé par un run d'avant garde sa piste."""
    from src.services import revue

    rt, artist = hocus
    artist.deezer_id = 14950
    ecart = {"piste": {"title": "Karma"}, "album": {"title": "Première Faze"}}
    cas = revue.cas_de_run("deezer_album_absent", None, "Karma", "disque absent", {"ecart": ecart})
    rt.data_manager.remplacer_signalements(artist.id, "deezer_album_absent", [cas])
    assert _lancer(hocus).crees == ["Intro (Première Faze) [Première Faze, musicbrainz]"]
