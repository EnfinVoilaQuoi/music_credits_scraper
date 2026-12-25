"""La même question, la même réponse chez tous les gates (C8, 2026-12-23).

Chaque ligne du tableau est posée à Deezer, Apple, Discogs et Spotify avec le même
artiste et la même durée : seul le titre ou le disque peut faire refuser. Spotify
ne donne pas le disque d'un ID (sauf la page complète, `identite["album"]`).
"""

import pytest

from src.models import Artist, Track
from src.utils.apple_identity import fiche_concorde
from src.utils.deezer_audit import criteres_de_la_ligne
from src.utils.deezer_identity import hit_concorde, variante_etrangere
from src.utils.discogs_identity import piste_concorde
from src.utils.objection_commune import generique_d_un_autre_disque, titre_servi_pour
from src.utils.spotify_identity import identite_concorde

DUREE = 200


def _deezer(titre, album, servi, disque):
    hit = {
        "title": servi,
        "artist": {"name": "Ana"},
        "album": {"title": disque},
        "duration": DUREE,
    }
    return hit_concorde(hit, artist_name="Ana", title=titre, album=album, previous_duration=DUREE)


def _fiche(titre, album):
    fiche = Track(title=titre, artist=Artist(name="Ana"), album=album)
    fiche.duration = DUREE
    fiche.durations_observees = {"ytmusic": DUREE}
    return fiche


def _apple(titre, album, servi, disque):
    return fiche_concorde(
        _fiche(titre, album),
        {
            "artistName": "Ana",
            "trackName": servi,
            "collectionName": disque,
            "trackTimeMillis": DUREE * 1000,
        },
    )


def _discogs(titre, album, servi, disque):
    return piste_concorde(_fiche(titre, album), servi, disque=disque, duree_piste="3:20")


def _spotify(titre, album, servi, disque):
    identite = {"name": servi, "artists": ["Ana"], "duration": DUREE, "album": disque}
    return identite_concorde(_fiche(titre, album), identite)


GATES = {"deezer": _deezer, "apple": _apple, "discogs": _discogs, "spotify": _spotify}

#: (titre de la fiche, son disque, titre servi, disque servi, accepté ?)
TABLEAU = [
    ("Intro (0.9)", "0.9", "Intro", "0.9", True),
    ("Intro (0.9)", "0.9", "Intro (0.9)", "0.9", True),
    ("Nuit", "Jour", "Nuit", "Jour", True),
    ("Nuit (Remix)", "Jour", "Nuit (Remix) [Mixed]", "Été", False),
    ("Nuit (Remix) [Mixed]", "Été (DJ Mix)", "Nuit (Remix) [Mixed]", "Été (DJ Mix)", True),
    ("Nuit", "Jour", "Nuit", "Été (DJ Mix)", False),
    # L'inverse : le segment ne prend pas l'ID du morceau entier (« HUMBLE. (Mixed)
    # [Trap Invasion 3] », 3 milliards d'écoutes, 2026-12-25).
    ("Nuit (Mixed) [Été 3]", "Été 3", "Nuit", "Jour", False),
    ("Nuit [Mixed]", "Été (DJ Mix)", "Nuit", "Jour", False),
    ("Nuit [Mixed]", "Été (DJ Mix)", "Nuit - Mixed", "Été (DJ Mix)", True),
    ("Nuit", "Jour", "Nuit", "Le tour (Live)", False),
    ("Nuit", "Jour", "Nuit", "Live à Paris", False),
    ("Nuit", "Jour", "Nuit", "Live At Open Air Gampel (2004)", False),
    ("Nuit", "Live à Paris", "Nuit", "Live à Paris", True),
    # « Live » n'est pas toujours un concert (mixtape, verbe anglais).
    ("Nuit", None, "Nuit", "Live From Section 8", True),
    ("Live In My Bed", "Undeniable", "Live in My Bed", "Live in My Bed", True),
]


@pytest.mark.parametrize("gate", GATES)
@pytest.mark.parametrize(("titre", "album", "servi", "disque", "accepte"), TABLEAU)
def test_tous_les_gates_repondent_pareil(gate, titre, album, servi, disque, accepte):
    ok, motif = GATES[gate](titre, album, servi, disque)
    assert ok is accepte, motif


@pytest.mark.parametrize("gate", ["deezer", "discogs"])
def test_un_generique_reste_sur_son_disque(gate):
    """« Intro » d'un autre disque ne passe pas parce que la fiche nomme le sien."""
    ok, motif = GATES[gate]("Intro (0.9)", "0.9", "Intro", "Autopsie Vol. 3")
    assert not ok
    assert "titre" in motif


def test_sans_le_disque_servi_le_titre_abrege_ne_suffit_pas():
    assert titre_servi_pour("Intro (0.9)", "0.9", "Intro", "0.9")
    assert not titre_servi_pour("Intro (0.9)", "0.9", "Intro", None)


def test_un_disque_inconnu_ne_se_compare_pas():
    assert not generique_d_un_autre_disque("Intro", "0.9", None)
    assert not generique_d_un_autre_disque("Intro", None, "0.9")
    assert generique_d_un_autre_disque("Intro", "0.9", "Autopsie Vol. 3")


def test_la_reparation_deezer_ne_prend_pas_l_intro_du_disque_pour_une_autre():
    """`repair_deezer_ids` retire sur `variante_etrangere` : 67 ID justes y
    passaient pour un titre étranger."""
    hit = {"title": "Intro", "artist": {"name": "Ana"}, "album": {"title": "0.9"}}
    assert not variante_etrangere(hit, title="Intro (0.9)", album="0.9")
    assert variante_etrangere(hit, title="Intro (0.9)")
    ligne = {
        "title": "Intro (0.9)",
        "album": "0.9",
        "artiste": "Ana",
        "is_featuring": 0,
        "primary_artist_name": None,
        "duree_independante": None,
        "artist_deezer_id": None,
    }
    assert hit_concorde(hit, **criteres_de_la_ligne(ligne))[0]
