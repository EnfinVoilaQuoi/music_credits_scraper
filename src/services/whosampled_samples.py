"""Orchestration PURE de la phase WhoSampled (hors fetch et hors base).

La phase du run (`services.credits._phase_whosampled`) fournit le navigateur
(route CDP) et la base ; ici, que des décisions testables hors ligne : l'URL de
la page artiste, le contrôle d'identité (ID Discogs contre les homonymes),
l'URL d'un morceau par son titre, et les lignes `track_samples` à poser pour une
fiche une fois sa page confirmée.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

from src.scrapers.whosampled_parse import PageArtiste, PageMorceau
from src.utils.title_matching import normalize_name
from src.utils.version_descriptors import au_titre_equivalent
from src.utils.whosampled_match import apparier_aux_genius, confirme_le_morceau, lignes_du_morceau


def slug_artiste(nom: str) -> str:
    """Le segment d'URL WhoSampled d'un artiste : espaces → tirets, espaces
    multiples réduits (« Jazzy Bazz » → « Jazzy-Bazz »). Best-effort : la liste
    EXACTE des morceaux vient ensuite de la page artiste, et chaque morceau est
    reconfirmé par l'ID YouTube — un slug approché ne pose donc jamais de faux."""
    return re.sub(r"\s+", "-", (nom or "").strip())


def url_artiste(nom: str) -> str:
    return f"/{slug_artiste(nom)}/"


def identite_concorde(page: PageArtiste, artist) -> bool:
    """La page artiste est-elle bien la NÔTRE ? Par l'ID Discogs d'abord (preuve
    contre les homonymes, déjà désambiguïsés chez WhoSampled) : deux ID présents
    doivent concorder. À défaut d'ID des deux côtés, par le nom normalisé.
    Prudent : un désaccord d'ID REFUSE, le reste de la phase s'abstient."""
    mien = getattr(artist, "discogs_id", None)
    if page.discogs_id and mien:
        return int(page.discogs_id) == int(mien)
    if page.nom and getattr(artist, "name", None):
        return normalize_name(page.nom) == normalize_name(artist.name)
    return False


def url_du_morceau(titre: str, morceaux: list[tuple[str, str]]) -> str | None:
    """L'URL WhoSampled du morceau au titre équivalent à `titre`, parmi les
    `(titre, url)` de la page artiste. None si aucun ou plusieurs (ambigu : le
    juge de titres unique, `version_descriptors`, ne tranche pas pour nous)."""
    fiches = [SimpleNamespace(title=t, _url=u) for t, u in morceaux]
    equivalents = au_titre_equivalent(titre, fiches)
    return equivalents[0]._url if len(equivalents) == 1 else None


def samples_a_poser(
    page: PageMorceau, track, genius_rows: list[dict]
) -> tuple[list[dict], str] | None:
    """Les lignes `track_samples` WhoSampled à poser pour `track`, une fois sa
    page CONFIRMÉE (ID YouTube, sinon titre). None si la page n'est pas la sienne
    (ID étranger, titre ambigu) : on n'écrit rien d'incertain. Les lignes sont
    appariées aux originaux Genius de la fiche (même original → union ou conflit
    de type visible au panneau). Une page confirmée sans sample rend `([], preuve)`."""
    preuve = confirme_le_morceau(page, track)
    if preuve is None:
        return None
    lignes = apparier_aux_genius(lignes_du_morceau(page), genius_rows or [])
    return lignes, preuve
