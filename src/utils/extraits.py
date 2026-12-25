"""Les EXTRAITS : le segment d'un DJ mix et les morceaux qu'il passe. Module PUR.

« HUMBLE. (Mixed) » n'est ni une version ni une édition de « HUMBLE. » : c'est un
passage du morceau, coupé et enchaîné par un DJ (décision utilisateur 2026-12-25).
Relation `extrait_de` de la fiche segment vers chaque morceau reconnu (colonne
`relationships`, forme unique `track_soeurs.serialiser_relations`). La cible se dit
par son titre, son interprète et sa page, jamais par un `track_id` : les lignes sœurs
partagent la même relation, chacune a sa propre ligne du morceau.

Un segment sans morceau en base reste un segment : ce qui les ÉCARTE (titres studio,
heatmap) lit `duree_youtube.segment_de_dj_mix`, jamais la présence du lien.
"""

from __future__ import annotations

import re

from src.utils.duree_youtube import segment_de_dj_mix
from src.utils.title_matching import normalize_title

#: Type de la relation, du segment vers chaque morceau qu'il passe.
TYPE = "extrait_de"

#: Provenance d'une relation posée par la règle.
ORIGINE_REGLE = "regle:dj_mix"

#: « (Mixed) », et ce que Genius met derrière (« (Mixed) [Trap Testament 3] »).
_MIXED = re.compile(r"\s*(?:[\(\[]\s*mixed\s*[\)\]]|\s[-–]\s+mixed\s*$).*$", re.IGNORECASE)


def morceaux_du_segment(titre: str | None) -> list[str]:
    """PUR. Les titres que le segment enchaîne : « Unholy / Sticky (Mixed) » →
    Unholy, Sticky. « / » entre espaces et hors parenthèses seulement."""
    parties, profondeur, debut = [], 0, 0
    texte = _MIXED.sub("", titre or "")
    for i, c in enumerate(texte):
        if c in "([":
            profondeur += 1
        elif c in ")]":
            profondeur = max(0, profondeur - 1)
        elif c == "/" and profondeur == 0 and texte[i - 1 : i + 2] == " / ":
            parties.append(texte[debut:i])
            debut = i + 1
    parties.append(texte[debut:])
    return [p.strip() for p in parties if p.strip()]


def originaux_du_segment(segment, fiches) -> list:
    """PUR. Les fiches de l'artiste (`fiches`) que le segment passe : même titre, même
    version (`titres_confondus` : un remix joué ne désigne jamais l'original). Titre
    générique, ou plusieurs fiches que l'interprète ne départage pas : rien."""
    from src.utils.version_descriptors import titre_generique

    if not segment_de_dj_mix(segment.title, segment.album):
        return []
    parties = morceaux_du_segment(segment.title)
    trouves: list = []
    for partie in parties:
        if titre_generique(partie):
            continue
        memes = [
            f
            for f in fiches
            if f is not segment
            and not segment_de_dj_mix(f.title, f.album)
            and _est_ce_morceau(partie, f, segment)
        ]
        choisi = _seul(memes, segment, partie, enchaine=len(parties) > 1)
        if choisi is not None and choisi not in trouves:
            trouves.append(choisi)
    return trouves


def _seul(memes: list, segment, partie: str, *, enchaine: bool):
    """La fiche que le segment passe, parmi celles au même titre : l'interprète du
    segment d'abord, puis (enchaînement, crédité au DJ ou à l'autre morceau) le morceau
    de l'artiste lui-même, puis le titre exact. Un segment d'UN morceau doit avoir son
    interprète sur la fiche, principal ou crédité (« Like That » : Metro Boomin)."""
    from src.utils.version_descriptors import meme_titre_normalise

    du_meme = [f for f in memes if _interprete(f) == _interprete(segment)]
    if not du_meme and not enchaine:
        du_meme = [f for f in memes if _credite(f, _interprete(segment))]
    if not enchaine:
        memes = du_meme
    for tri in (
        du_meme,
        [f for f in memes if not f.is_featuring],
        [f for f in du_meme if meme_titre_normalise(f.title, partie)],
    ):
        if len(memes) == 1:
            break
        if len(tri) == 1:
            memes = tri
    return memes[0] if len(memes) == 1 else None


def _credite(fiche, interprete: str) -> bool:
    from src.utils.title_matching import normalize_name

    return any(normalize_name(c.name) == interprete for c in fiche.credits)


def _est_ce_morceau(partie: str, fiche, segment) -> bool:
    """Même titre, même version. Un « (Remix) » sans nom ne désigne personne : le DJ
    joue souvent le sien (« Hotline Bling (Remix) » n'est pas celui de DaBaby). Une
    fiche où l'artiste n'est qu'auteur ou samplé (reprise KIDZ BOP de « Bad Blood »)
    n'est le morceau joué que si le segment a le même interprète."""
    from src.utils.version_descriptors import (
        est_un_remix,
        meme_titre_normalise,
        porte_une_version,
        remixeur_du_titre,
        titres_confondus,
    )

    if not titres_confondus(partie, fiche.title):
        return False
    if est_un_remix(partie) and not remixeur_du_titre(partie):
        return False
    if fiche.secondary_role and _interprete(fiche) != _interprete(segment):
        return False
    return not (porte_une_version(partie) or porte_une_version(fiche.title)) or (
        meme_titre_normalise(partie, fiche.title)
    )


def _interprete(fiche) -> str:
    from src.utils.title_matching import normalize_name

    return normalize_name(
        fiche.primary_artist_name or (fiche.artist.name if fiche.artist else "") or ""
    )


def relations_d_extrait(segment) -> list[dict]:
    return [
        r for r in (segment.relationships or []) if isinstance(r, dict) and r.get("type") == TYPE
    ]


def manquantes(segment, originaux, artiste: str) -> list[dict]:
    """PUR. Les relations `extrait_de` que le segment n'a pas encore."""
    deja = {normalize_title(r.get("title") or "") for r in relations_d_extrait(segment)}
    return [
        {
            "type": TYPE,
            "title": o.title,
            "artist": o.primary_artist_name or artiste,
            "url": o.genius_url,
            "origine": ORIGINE_REGLE,
        }
        for o in originaux
        if normalize_title(o.title or "") not in deja
    ]
