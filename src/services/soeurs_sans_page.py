"""Relie une fiche SANS page Genius à la page d'un autre artiste (2026-12-21).

Une piste vue par la plateforme chez un invité naît sans page ; Genius la range
chez son principal, où la base l'a déjà : deux lignes SŒURS que rien ne relie,
famille d'audit `soeur_non_reliee`. La preuve est complète quand le catalogue
donne aux deux le même ID (ISRC, Spotify ou Deezer), le même titre normalisé,
version comprise, et la même durée à `ECART_S` près. Le crédit de l'artiste,
lui, se lit au détail Genius à la pose (`chimeres_genius.reposer_page`) : non
crédité, la fiche n'est pas touchée.
"""

from __future__ import annotations

import collections
from dataclasses import dataclass

from src.utils.version_descriptors import meme_titre_normalise, titre_generique

#: Écart (s) entre les durées des deux fiches.
ECART_S = 2
#: Les ID qui désignent un enregistrement.
COLONNES = ("isrc", "spotify_id", "deezer_id")


@dataclass(frozen=True)
class Paire:
    """`fiche` (sans page) à relier à la page de `page` ; `deja` : la fiche du
    même artiste qui porte déjà cette page (alors une fusion, pas un lien)."""

    fiche: dict
    page: dict
    preuves: tuple[str, ...]
    deja: int | None = None


def paires_a_relier(pistes) -> list[Paire]:
    """PUR. Les paires prouvées, une par fiche ; une fiche que ses ID mènent à
    deux pages différentes est écartée. `pistes` : lignes à clés `id`,
    `artist_id`, `genius_id`, `title`, `duration` et `COLONNES`."""
    index: dict = collections.defaultdict(list)
    portees: dict = {}
    for t in pistes:
        if not t["genius_id"]:
            continue
        portees.setdefault((t["artist_id"], t["genius_id"]), t["id"])
        for col in COLONNES:
            if t[col]:
                index[col, str(t[col]).upper()].append(t)
    paires = []
    for t in pistes:
        if t["genius_id"] or not t["duration"] or titre_generique(t["title"]):
            continue
        pages: dict = {}
        preuves = []
        for col in COLONNES:
            for p in index.get((col, str(t[col] or "").upper()), ()) if t[col] else ():
                if p["artist_id"] == t["artist_id"]:
                    continue
                pages.setdefault(p["genius_id"], p)
                if col not in preuves:
                    preuves.append(col)
        if len(pages) != 1:
            continue
        ((gid, page),) = pages.items()
        if not page["duration"] or abs(int(page["duration"]) - int(t["duration"])) > ECART_S:
            continue
        if not meme_titre_normalise(t["title"], page["title"]):
            continue
        paires.append(Paire(t, page, tuple(preuves), portees.get((t["artist_id"], gid))))
    return paires
