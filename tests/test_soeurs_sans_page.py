"""Fiche sans page Genius, même enregistrement que la page d'un autre artiste."""

import pytest

from src.services.soeurs_sans_page import paires_a_relier


def _p(id_, artist_id, genius_id=None, title="Gangsta Shit", duration=200, **ids):
    base = {"isrc": None, "spotify_id": None, "deezer_id": None, **ids}
    return {
        "id": id_,
        "artist_id": artist_id,
        "genius_id": genius_id,
        "title": title,
        "duration": duration,
        **base,
    }


def test_meme_isrc_meme_titre_meme_duree():
    (paire,) = paires_a_relier([_p(1, 1, isrc="FR1"), _p(2, 2, 99, duration=201, isrc="fr1")])
    assert paire.fiche["id"] == 1 and paire.page["genius_id"] == 99
    assert paire.preuves == ("isrc",) and paire.deja is None


@pytest.mark.parametrize(
    "page",
    [
        _p(2, 2, 99, duration=210, isrc="FR1"),
        _p(2, 2, 99, title="Gangsta Shit (Remix)", isrc="FR1"),
        _p(2, 2, 99, isrc="FR2"),
        _p(2, 1, 99, isrc="FR1"),  # le même artiste : `ids_partages`
        _p(2, 2, isrc="FR1"),  # aucune page
    ],
)
def test_une_preuve_manque(page):
    assert paires_a_relier([_p(1, 1, isrc="FR1"), page]) == []


def test_deux_pages_differentes_ne_relient_pas():
    pistes = [_p(1, 1, isrc="FR1"), _p(2, 2, 99, isrc="FR1"), _p(3, 3, 100, isrc="FR1")]
    assert paires_a_relier(pistes) == []


def test_un_titre_generique_ne_se_relie_pas():
    pistes = [_p(1, 1, title="Intro", isrc="FR1"), _p(2, 2, 99, title="Intro", isrc="FR1")]
    assert paires_a_relier(pistes) == []


def test_la_page_deja_chez_l_artiste_est_une_fusion():
    pistes = [_p(1, 1, isrc="FR1"), _p(2, 2, 99, isrc="FR1"), _p(3, 1, 99, isrc="FR9")]
    assert paires_a_relier(pistes)[0].deja == 3
