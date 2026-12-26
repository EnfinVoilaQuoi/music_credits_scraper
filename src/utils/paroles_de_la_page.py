"""Les paroles de la base contre la page Genius GARDÉE dont elles viennent — module PUR.

Lire la page comme le scraper (`BeautifulSoup`) prendrait plus d'une heure sur toute la
base. Ici : trois lignes de la fiche cherchées telles quelles dans la page, et la longueur
des deux textes ; seul un écart fait comparer mot à mot.
"""

from __future__ import annotations

import html
import re

from src.utils.concordance_paroles import bigrammes

_CONTENEUR = 'data-lyrics-container="true"'
_HORS_TEXTE = 'data-exclude-from-selection="true"'
_BALISE = re.compile(r"<[^>]*>")
#: Une ligne sans rien que le HTML écrirait autrement (apostrophe, guillemet, « & »).
_LIGNE_SIMPLE = re.compile(r"[^\W_][\w ,.!?-]{14,}")
#: Part des paires de mots de la fiche que sa page porte : dessous, un autre texte.
MEME_TEXTE = 0.6
#: Part des paires de mots de la page que la fiche porte : dessous, il en manque.
TEXTE_ENTIER = 0.7
#: Paires de mots de la page à partir desquelles elle a de vraies paroles.
PAIRES_MIN = 40


def _zone(page: str) -> str:
    """Du premier conteneur de paroles à la fin du dernier (à sa borne la plus proche)."""
    debut, dernier = page.find(_CONTENEUR), page.rfind(_CONTENEUR)
    if debut < 0:
        return ""
    fin = page.find("LyricsFooter", dernier)
    return page[debut : fin if fin > 0 else dernier + 60_000]


def texte_de_la_page(page: str) -> str:
    """Les paroles de la page, sans balises ; ce qui suit le dernier conteneur est coupé
    à la première fermeture de ses `<div>`."""
    morceaux = []
    for bloc in _zone(page).split(_CONTENEUR)[1:]:
        morceaux.append(_sans_hors_texte(_jusqu_a_sa_fermeture(bloc)))
    texte = "\n".join(morceaux).replace("<br/>", "\n").replace("<br>", "\n")
    return html.unescape(_BALISE.sub(" ", texte))


def _jusqu_a_sa_fermeture(bloc: str, balise: str = "div") -> str:
    profondeur = 1
    for m in re.finditer(rf"<(/?){balise}\b", bloc):
        profondeur += -1 if m[1] else 1
        if not profondeur:
            return bloc[bloc.find(">") + 1 : m.start()]
    return bloc[bloc.find(">") + 1 :]


def _sans_hors_texte(bloc: str) -> str:
    """Sans l'en-tête (contributeurs, traductions, présentation) ni l'image que la page
    exclut : un `<div>`, ou un `<span>` (« Laissez-moi » de Keny Arkana)."""
    while (i := bloc.find(_HORS_TEXTE)) >= 0:
        debut = bloc.rfind("<", 0, i)
        balise = re.match(r"<(\w+)", bloc[debut:])
        dedans = _jusqu_a_sa_fermeture(bloc[i:], balise[1] if balise else "div")
        fin = bloc.find(dedans, i) + len(dedans)
        bloc = bloc[:debut] + bloc[max(fin, i + len(_HORS_TEXTE)) :]
    return bloc


def _semblable(paroles: str, page: str) -> bool:
    """Le début, le milieu et la fin de la fiche sont dans la page, à longueur voisine."""
    lignes = [x.strip() for x in paroles.splitlines() if x.strip()]
    simples = [x for x in lignes if _LIGNE_SIMPLE.fullmatch(x)]
    if len(simples) < 3:
        return False
    if any(x not in page for x in (simples[0], simples[len(simples) // 2], simples[-1])):
        return False
    return len(lignes) >= TEXTE_ENTIER * _zone(page).count("<br")


def ecart_de_paroles(paroles: str | None, page: str) -> str | None:
    """« autre », « tronquées », « absentes », ou None : la fiche dit ce que dit sa page."""
    if paroles and _semblable(paroles, page):
        return None
    siennes, lues = bigrammes(paroles), bigrammes(texte_de_la_page(page))
    if len(lues) < PAIRES_MIN:
        return None
    if not siennes:
        return "absentes"
    communes = len(siennes & lues)
    if communes < MEME_TEXTE * len(siennes):
        return "autre"
    return "tronquées" if communes < TEXTE_ENTIER * len(lues) else None
