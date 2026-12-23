"""La présélection de `au_titre_equivalent` ne rate aucun équivalent (C13, 2026-12-23).

Mesuré le même jour sur 42 584 titres de la base : aucun écart avec la comparaison à
toutes les fiches, ~18 fois plus vite."""

from types import SimpleNamespace

import pytest

from src.utils.version_descriptors import au_titre_equivalent, titres_equivalents

#: Une paire par façon d'être équivalents que connaît `meme_enregistrement`.
PAIRES = [
    ("Nuit", "NUIT"),
    ("Gold Digger", "Golddigger"),
    ("J’te parle", "J' te parle"),
    ("Nudes (Live at AK Studios)", "Nudes - Live"),
    ("Fucked Up 3", "F****d Up 3"),
    ("Argent, Drogue & Sexe", "Argent, Drogue et Sexe"),
    ("Today Is a Good Day (Darina)", "Today Is a Good Day (feat. Darina)"),
    ("Un pour la plume", "1 pour la plume"),
    ("C’est arrivé près d’chez toi", "C'est arrivé près de chez toi"),
    ("Bouge de là (Part. 1)", "Bouge de là, Pt. 1"),
    ("愛", "愛"),
    ("???", "???"),
]


def _fiches(*titres):
    return [SimpleNamespace(title=t) for t in titres]


@pytest.mark.parametrize("paire", PAIRES)
def test_la_preselection_ne_rate_aucun_equivalent(paire):
    for a, b in (paire, paire[::-1]):
        assert titres_equivalents(a, b), "la paire doit être équivalente"
        rendues = au_titre_equivalent(a, _fiches("Autre chose", b, "Encore autre"))
        assert [f.title for f in rendues] == [b]


def test_memes_reponses_que_la_comparaison_complete():
    titres = [t for paire in PAIRES for t in paire] + ["Nuit (Remix)", "Nuit (Live)", None, ""]
    fiches = _fiches(*titres)
    for t in titres:
        attendues = [f for f in fiches if titres_equivalents(f.title, t)]
        assert au_titre_equivalent(t, fiches) == attendues, t


def test_un_titre_renomme_est_relu():
    """Le rangement est gardé par les TITRES, pas par la liste."""
    fiches = _fiches("Nuit", "Jour")
    assert len(au_titre_equivalent("Aube", fiches)) == 0
    fiches[1].title = "Aube"
    assert au_titre_equivalent("Aube", fiches) == [fiches[1]]
