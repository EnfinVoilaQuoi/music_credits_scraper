"""Suivre le titre que Genius donne aujourd'hui à une page (décision utilisateur
2026-12-29) : la base gardait celui du premier passage (« Un peu plus bas, c'est
l'enfer » de SCH, devenu « Précipices », que Deezer dit aussi). Module PUR."""

from __future__ import annotations

import re
from collections.abc import Iterable

from src.utils.inedits import titre_sans_marqueur
from src.utils.title_matching import clean_stored_title
from src.utils.version_descriptors import (
    meme_titre_normalise,
    porte_une_version,
    titres_equivalents,
)

#: Ce que Genius écrit à la place d'un titre : page supprimée, doublon, faux morceau.
_PAS_UN_TITRE = re.compile(
    r"^\W*(deleted?|duplicate|dup|untitled)\W*$|\b(duplicate|dup)\W*$|\[fake song\]", re.I
)


def titre_a_suivre(
    base: str | None, page: str | None, plateformes: Iterable[str | None] = ()
) -> str | None:
    """Le titre à poser, ou None si celui de la base reste.

    Il reste quand seule la typographie change, quand la page ne porte plus un titre
    (« DELETED »), quand Deezer ou Spotify (`plateformes`) dit le nôtre et pas le sien,
    et quand la page a perdu la version que le nôtre précise (« Anomaly - Rehearsal
    Demo ») : la fiche passerait pour l'original."""
    neuf = clean_stored_title(titre_sans_marqueur(page))
    if not base or not neuf or meme_titre_normalise(base, neuf) or _PAS_UN_TITRE.search(neuf):
        return None
    if porte_une_version(base) and not porte_une_version(neuf):
        return None
    lus = [p for p in plateformes if p]
    if any(titres_equivalents(base, p) for p in lus) and not any(
        titres_equivalents(neuf, p) for p in lus
    ):
        return None
    return neuf
