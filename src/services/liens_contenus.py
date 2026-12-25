"""Poser la relation `contient` (medleys, chantier du 2026-10-29).

Le modèle et la règle sont PURS (`utils.contenants`) ; ici, l'écriture : la
relation va dans la colonne `relationships` du contenant par l'écrivain dédié
(`record_relationships`, forme unique, jamais de clé locale), marquée de sa
provenance — `manuel` (décision consignée en table `corrections`, exportée) ou
`regle:titres_joints` — pour survivre à l'alignement des lignes sœurs sur une
page Genius relue (`track_soeurs.avec_relations_manuelles`).

La règle tourne en fin d'étape discographie (`lier_par_la_regle`, 2026-10-29,
après simulation sur toute la base : 3 medleys de Kanye ; ceux de Flynt et de
Médine étaient déjà posés à la main) ; `scripts/poser_contenants.py --regle`
la simule.
"""

from __future__ import annotations

from src.utils import contenants, extraits


def relations_avec(track, contenus, artiste: str, origine: str) -> tuple[list, list]:
    """PUR. `(relations de la fiche, contenus ajoutés)` : la relation vers
    chaque contenu qu'elle n'a pas déjà."""
    relations = [dict(r) for r in track.relationships or []]
    deja = set(contenants.ids_contenus(track))
    ajoutes = []
    for c in contenus:
        if c.id in deja or c.id == track.id:
            continue
        relations.append(contenants.relation_vers(c, artiste, origine))
        deja.add(c.id)
        ajoutes.append(c)
    return relations, ajoutes


def lier(dm, track, contenus, artiste: str, origine: str, *, apply: bool) -> list:
    """Lie `track` à ses `contenus` ; rend les contenus ajoutés (à blanc :
    ceux qui le seraient)."""
    relations, ajoutes = relations_avec(track, contenus, artiste, origine)
    if apply and ajoutes:
        dm.record_relationships(track.id, relations)
        track.relationships = relations
    return ajoutes


def propositions(fiches, refuses=None) -> list[tuple[object, list]]:
    """PUR. `[(contenant, contenus)]` que la règle des titres joints propose
    parmi les fiches d'UN artiste, hors liens déjà posés et hors liens REFUSÉS
    (`refuses(contenant)` → clés `corrections_fiches.cle_contenu`)."""
    from src.utils.corrections_fiches import cle_contenu

    resultat = []
    for t in fiches:
        contenus = contenants.proposer_contenus(t, fiches)
        if not contenus:
            continue
        deja = set(contenants.ids_contenus(t))
        refus = refuses(t) if refuses else set()
        manquants = [c for c in contenus if c.id not in deja and cle_contenu(c) not in refus]
        if manquants:
            resultat.append((t, manquants))
    return resultat


def lier_par_la_regle(dm, artiste: str, fiches) -> list[str]:
    """Pose les liens que la règle des titres joints propose parmi les
    `fiches` d'UN artiste (fin de l'étape discographie) ; rend « medley ⊃
    contenus » pour chaque medley lié."""
    from src.utils.corrections_fiches import contenus_refuses

    faits = []
    for t, contenus in propositions(fiches, contenus_refuses):
        ajoutes = lier(dm, t, contenus, artiste, contenants.ORIGINE_REGLE, apply=True)
        if ajoutes:
            faits.append(f"{t.title} ⊃ " + " + ".join(c.title for c in ajoutes))
    return faits


def lier_extraits(dm, artiste: str, fiches, *, apply: bool = True) -> list[tuple]:
    """Relie chaque segment de DJ mix aux morceaux de l'artiste qu'il passe
    (`utils.extraits`, fin de l'étape discographie). Rend `[(segment, relations
    ajoutées)]`."""
    faits = []
    for t in fiches:
        neuves = extraits.manquantes(t, extraits.originaux_du_segment(t, fiches), artiste)
        if not neuves:
            continue
        if apply:
            relations = [*(t.relationships or []), *neuves]
            dm.record_relationships(t.id, relations)
            t.relationships = relations
        faits.append((t, neuves))
    return faits


def delier(dm, track, contenus, *, apply: bool) -> list:
    """Retire la relation `contient` de `track` vers `contenus` (lignes sœurs
    comprises) et la REFUSE : sans refus, la règle des titres joints la
    reposerait au run suivant. Rend les contenus qui étaient liés."""
    from src.utils.corrections_fiches import memoriser_contenu_refuse

    lies = set(contenants.ids_contenus(track))
    retires = [c for c in contenus if c.id in lies]
    if apply and contenus:
        dm.retirer_contenus(track.id, [c.id for c in contenus])
        for c in contenus:
            memoriser_contenu_refuse(track, c)
    return retires
