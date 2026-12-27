"""Une règle du panneau ne repose jamais un ID Deezer refusé (2026-12-28).

Le 2026-12-27, quatre fiches ont repris un ID retiré à la main (Eminem « 313 » et
« Tonite », Busta Flex et Kool Shen « Outro »), et d'autres l'ont reçu en édition :
`fiche_du_meme_disque` et `edition_du_meme_disque` ne lisaient pas les refus."""

from __future__ import annotations

import pytest

from src.models import Artist, Track
from src.services import politiques_revue as pol
from src.services import revue
from src.services.panneau.correcteurs import deezer as correcteurs
from src.services.panneau.modele import A_L_HUMAIN
from src.utils import corrections_fiches as cf

EMINEM = 13
PISTE = 4405708411
EP = {"id": 1143499281, "title": "Infinite EP", "artist_id": EMINEM, "record_type": "ep"}


@pytest.fixture
def artiste(data_manager):
    a = Artist(name="Eminem")
    a.id = data_manager.save_artist(a)
    return a


def _fiche(dm, artiste, titre, genius_id, duree):
    t = Track(title=titre, artist=artiste, album="Infinite")
    t.genius_id, t.duration, t.durees_editions = genius_id, duree, ()
    t.id = dm.save_track(t)
    return t


def _cas(duree, titre="313"):
    ecart = {"piste": {"id": PISTE, "title": titre, "duration": duree}, "album": EP}
    return revue.Cas("deezer_absent", None, titre, "", 0, {"ecart": ecart}, "k")


def _juger(cas, *fiches):
    return pol.arbitrage_deezer(
        cas, None, revue.contexte(list(fiches)), {}, {EMINEM}, lire_deezer=lambda _i: None
    )


@pytest.mark.parametrize(
    ("duree", "action"), [(250, "deezer_rattacher_fiche"), (230, "deezer_edition")]
)
def test_une_fiche_ne_reprend_pas_l_id_qu_elle_refuse(data_manager, artiste, duree, action):
    """En principal (même durée) comme en édition (autre durée) : l'humain."""
    originale = _fiche(data_manager, artiste, "313", 391, 251)
    avant = _juger(_cas(duree), originale)
    assert (avant.action, avant.cible_id) == (action, originale.id)

    cf.memoriser_deezer_refuse(originale, PISTE)
    assert _juger(_cas(duree), originale) is A_L_HUMAIN


def test_un_refus_ne_ferme_pas_la_piste_aux_autres_fiches(data_manager, artiste):
    """Swift Guad « Majeur & Vacciné » : refusée par la fiche de 215 s, la piste de
    137 s est celle d'une autre."""
    refusante = _fiche(data_manager, artiste, "313", 391, 251)
    autre = _fiche(data_manager, artiste, "313 ", 392, 250)
    cf.memoriser_deezer_refuse(refusante, PISTE)
    arbitrage = _juger(_cas(250), refusante, autre)
    assert (arbitrage.action, arbitrage.cible_id) == ("deezer_rattacher_fiche", autre.id)


def test_le_refus_d_une_autre_piste_ne_change_rien(data_manager, artiste):
    originale = _fiche(data_manager, artiste, "313", 391, 251)
    cf.memoriser_deezer_refuse(originale, PISTE + 1)
    assert _juger(_cas(250), originale).cible_id == originale.id


@pytest.mark.parametrize(
    "correcteur", [correcteurs._deezer_rattacher_fiche, correcteurs._deezer_edition]
)
def test_un_correcteur_automatique_leve_sur_un_refus(data_manager, artiste, correcteur):
    """Dernier rempart, quelle que soit la règle qui a désigné la fiche."""
    originale = _fiche(data_manager, artiste, "313", 391, 251)
    cf.memoriser_deezer_refuse(originale, PISTE)
    artiste.tracks = data_manager.get_artist_tracks(artiste.id)
    with pytest.raises(LookupError, match="refuse la piste Deezer"):
        correcteur(data_manager, None, _cas(250), artiste=artiste, cible_id=originale.id)
    (relue,) = data_manager.get_artist_tracks(artiste.id)
    assert relue.deezer_id is None
    assert data_manager.get_track_editions(originale.id) == []
