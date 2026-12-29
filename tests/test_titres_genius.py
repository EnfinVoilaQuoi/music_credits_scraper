"""Le titre d'une fiche suit sa page Genius (décision utilisateur 2026-12-29)."""

import json

import pytest

from src.models import Artist, Track
from src.persistence import brut
from src.services import gestes_fiche
from src.services.titres_genius import suivre_les_titres
from src.utils.pages_gardees import URL_GENIUS
from src.utils.titre_de_la_page import titre_a_suivre


@pytest.mark.parametrize(
    ("base", "page", "plateformes", "attendu"),
    [
        ("Un peu plus bas, c’est l’enfer", "Précipices", ["Précipices"], "Précipices"),
        ("IO Love", "No Love", [], "No Love"),
        ("Souleros [V2]", "Me2 [V2]*", [], "Me2 [V2]"),
        # Seule la typographie change.
        ("Eternel", "Éternel", [], None),
        # Plus un titre.
        ("Godzilla Remix", "DELETED", [], None),
        ("Talk To Me Nice", "Untitled", [], None),
        ("Blessings (Extended Version)", "Blessings (Extended Version) duplicate", [], None),
        ("I Don’t Know", "I Don’t Know [Fake Song]", [], None),
        # Une plateforme porte le nôtre ; les deux : la page l'emporte.
        ("Intro : Flingué Au Berceau", "Flingué au berceau", ["Intro : Flingué Au Berceau"], None),
        ("Erase Me", "Erase Me (Main)", ["Erase Me (Main)"], "Erase Me (Main)"),
        # La page a perdu la version : la fiche passerait pour l'original.
        ("Anomaly - Rehearsal Demo", "Anomaly", [], None),
        ("Titre", "", [], None),
    ],
)
def test_titre_a_suivre(base, page, plateformes, attendu):
    assert titre_a_suivre(base, page, plateformes) == attendu


def _garder(genius_id, titre):
    corps = {"response": {"song": {"id": genius_id, "title": titre}}}
    brut.consigner("genius_api", URL_GENIUS.format(id=genius_id), 200, json.dumps(corps).encode())


@pytest.fixture
def fiche(data_manager, tmp_path, monkeypatch):
    monkeypatch.setattr(brut, "SOURCES_ACTIVES", {"genius_api"})
    monkeypatch.setattr(brut, "CHEMIN", tmp_path / "brut.db")
    artiste = Artist(name="SCH")
    artiste.id = data_manager.save_artist(artiste)
    t = Track(title="Un peu plus bas, c’est l’enfer", artist=artiste, genius_id=7)
    data_manager.save_track(t)
    _garder(7, "Précipices")
    yield t
    brut.fermer()


def _titre(dm, track):
    return next(t.title for t in dm.get_artist_tracks(track.artist.id) if t.id == track.id)


def test_la_fiche_prend_le_titre_de_sa_page(data_manager, fiche):
    fiches = data_manager.get_artist_tracks(fiche.artist.id)
    assert suivre_les_titres(data_manager, fiches, appliquer=False)
    assert _titre(data_manager, fiche) == fiche.title
    assert [f[2] for f in suivre_les_titres(data_manager, fiches)] == ["Précipices"]
    assert _titre(data_manager, fiche) == "Précipices"
    assert suivre_les_titres(data_manager, data_manager.get_artist_tracks(fiche.artist.id)) == []


def test_un_titre_saisi_a_la_main_ne_bouge_pas(data_manager, fiche):
    gestes_fiche.renommer(data_manager, fiche, "Mon titre")
    fiches = data_manager.get_artist_tracks(fiche.artist.id)
    assert suivre_les_titres(data_manager, fiches) == []
    assert _titre(data_manager, fiche) == "Mon titre"


def test_sans_brut_rien(data_manager, fiche, monkeypatch):
    from src.services import titres_genius

    def absent():
        raise brut.DonneesAbsentes("aucun brut")

    monkeypatch.setattr(titres_genius, "PagesGardees", absent)
    assert suivre_les_titres(data_manager, [fiche]) == []
