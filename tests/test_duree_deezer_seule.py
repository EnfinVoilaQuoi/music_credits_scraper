"""Deezer annonce parfois une durée que son lecteur ne joue pas (2026-12-29) : seule contre
deux catalogues d'accord entre eux, elle cède. Écoutes de l'utilisateur : « In Retrospect »,
« Putain de journée », « Numb Numb Juice »."""

import pytest
from sqlalchemy import text

from src.models import Artist, Track
from src.utils.observation import Observation
from src.utils.reconcile import DISCOGRAPHY_PRIORITIES, reconcile, resoudre_duree
from src.utils.vote_durees import deezer_seul_contre_tous


def _obs(**durees):
    return [Observation("duration", v, s) for s, v in durees.items()]


def _verdict(durees, **options):
    return resoudre_duree(
        _obs(**durees), DISCOGRAPHY_PRIORITIES["duration"], "Titre", **options
    ).value


@pytest.mark.parametrize(
    ("durees", "attendue"),
    [
        ({"deezer": 301, "discogs": 288, "ytmusic": 289, "spotify_web": 288}, 289),
        ({"deezer": 116, "youtube": 107, "spotify_web": 108, "reccobeats": 108}, 107),
    ],
)
def test_deezer_seul_contre_deux_catalogues_d_accord_cede(durees, attendue):
    assert _verdict(durees) == attendue


@pytest.mark.parametrize(
    "durees",
    [
        {"deezer": 301, "ytmusic": 289},  # un seul catalogue contre
        {"deezer": 301, "spotify_web": 288, "reccobeats": 288},  # deux sources, une voix
        {"deezer": 155, "youtube": 148, "spotify_web": 148, "discogs": 156},  # soutenu
        {"deezer": 301, "youtube": 288, "spotify_web": 250},  # désaccord entre eux
        {"deezer": 301, "youtube": 297, "spotify_web": 298},  # même enregistrement
        {"youtube": 288, "spotify_web": 288},  # pas de Deezer
        {"deezer": 203, "manual": 190},  # saisie à la main : elle tranche seule
        {"deezer": 301, "youtube": 288, "spotify_web": 288, "manual": 301},
    ],
)
def test_dans_le_doute_deezer_garde_sa_voix(durees):
    assert not deezer_seul_contre_tous(durees)


def test_une_edition_connue_explique_l_ecart():
    durees = {"deezer": 301, "youtube": 288, "spotify_web": 288}
    assert _verdict(durees, editions=(288,)) == 301
    assert _verdict(durees, editions=(301,)) == 301


def test_l_ecriture_en_base_connait_les_editions(data_manager):
    """Le dépôt ne lisait pas les éditions : leur protection ne jouait qu'en théorie."""
    artiste = Artist(name="Caballero & JeanJass")
    artiste.id = data_manager.save_artist(artiste)
    durees = {}
    for titre, edition in (("Sur mon nom", 255), ("In Retrospect", None)):
        t = Track(title=titre, artist=artiste)
        t.id = data_manager.save_track(t)
        if edition:
            data_manager.record_track_edition(
                t.id, "Double Hélice 2", title=titre, source="deezer", duration=edition
            )
        for source, d in (("deezer", 263), ("reccobeats", 255), ("youtube", 256)):
            data_manager.record_duration_observation(t.id, d, source)
        with data_manager.engine.connect() as conn:
            durees[titre] = conn.execute(
                text("SELECT duration FROM tracks WHERE id = :t"), {"t": t.id}
            ).scalar()
    assert durees == {"Sur mon nom": 263, "In Retrospect": 256}


def test_le_lecteur_s_en_remet_a_la_colonne():
    """Il n'a pas les éditions : la colonne écrite dit ce que l'écrivain a jugé."""
    obs = _obs(deezer=301, youtube=288, spotify_web=288)
    assert reconcile(obs, track_duration=301)["duration"].value == 301
    assert reconcile(obs, track_duration=288)["duration"].value == 288
