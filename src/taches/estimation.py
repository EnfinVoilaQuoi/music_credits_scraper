"""Combien de temps prendra une tâche ? D'après l'HISTORIQUE des runs, pas
d'après l'avancement : 50 % affichés pendant tout l'audit de fin de run donnaient
un « reste » qui montait avec la durée (2026-12-22).

La règle, mesurée sur 1 886 runs (chacun prédit par ceux d'avant) : la médiane
des 3 derniers runs de la même commande chez le même artiste, à taille proche ;
sinon celle des 15 runs de la même commande les plus proches par la taille. Un
run ciblé tombe à un facteur 2 près dans 68 à 76 % des cas. Les commandes
d'`IMPREVISIBLES`, sur un artiste entier, n'y sont que dans 31 à 46 % des cas :
elles n'ont pas d'estimation. PUR : ni base, ni horloge.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime
from statistics import median

from src.taches.modele import ACTIFS, Etat, Execution, Tache, artiste_de

#: Un run allé au bout : sa durée renseigne.
_ABOUTIES = frozenset({Etat.OK, Etat.EN_HAUSSE, Etat.PARTIEL})
#: Sur un artiste ENTIER, leur durée dépend trop de ce qui manque à la base.
IMPREVISIBLES = frozenset({"credits", "enrich", "cycle"})
_ECART_DE_TAILLE = 3
_VOISINS = 15
_VOISINS_MIN = 5


def _commande(args: Sequence[str]) -> str:
    """La clé des durées ; une MàJ de certifs par source (SNEP 2 min, RIAA bien plus)."""
    if args[0] != "certifs":
        return args[0]
    return " ".join(args if "update" in args[1:2] else args[:2])


def nombre_de_fiches(args: Sequence[str]) -> int | None:
    """Le nombre de fiches d'un run ciblé (`--fiches 1,2`), None sinon."""
    for i, a in enumerate(args[:-1]):
        if a == "--fiches":
            return len([x for x in args[i + 1].split(",") if x.strip()]) or None
    return None


def duree_prevue(tache: Tache, historique: Sequence[Execution]) -> float | None:
    """Secondes, ou None quand l'historique ne permet rien d'honnête.
    `historique` du plus ancien au plus récent."""
    args = tache.args
    if not args:
        return None
    commande, artiste, n = _commande(args), artiste_de(tache), nombre_de_fiches(args)
    if n is None and commande in IMPREVISIBLES:
        return None
    pareils = [
        (ex, m, ex.duree_s)
        for ex in historique
        if ex.issue in _ABOUTIES
        and ex.duree_s
        and _commande(ex.args) == commande
        and ((m := nombre_de_fiches(ex.args)) is None) == (n is None)
    ]
    if artiste is not None:
        siens = [
            d
            for ex, m, d in pareils
            if artiste_de(ex) == artiste
            and (n is None or max(m, n) <= _ECART_DE_TAILLE * min(m, n))
        ]
        if siens:
            return median(siens[-3:])
    recents = pareils[-150:]
    if n is not None:
        recents = sorted(recents, key=lambda x: abs(math.log(x[1] / n)))[:_VOISINS]
    else:
        recents = recents[-_VOISINS:]
    return median(d for _, _, d in recents) if len(recents) >= _VOISINS_MIN else None


def duree_au_rythme(t: Tache) -> float | None:
    """La durée totale au rythme vu à la DERNIÈRE progression : entre deux
    morceaux, elle ne bouge pas (elle montait avec l'horloge). Seulement pour
    `enrich`, une étape unique : ailleurs l'avancement repart à chaque étape."""
    if t.args[:1] != ("enrich",) or t.debut is None or t.progression_le is None:
        return None
    if t.total <= 1 or t.courant * 20 < t.total:
        return None
    return (t.progression_le - t.debut).total_seconds() * t.total / t.courant


def en_clair(secondes: float) -> str:
    """Arrondi à ce que l'estimation vaut : pas de secondes."""
    if secondes < 60:
        return "moins d'1 min"
    minutes = round(secondes / 60)
    if minutes < 60:
        return f"~{minutes} min"
    h, m = divmod(5 * round(minutes / 5), 60)
    return f"~{h} h {m:02d}"


def annonce(t: Tache, prevue: float | None, maintenant: datetime) -> str | None:
    """Ce que la liste dit de la durée d'une tâche ; None = rien à dire."""
    if t.etat is Etat.EN_ATTENTE:
        return f"durée {en_clair(prevue)}" if prevue is not None else None
    if t.etat not in ACTIFS or t.debut is None:
        return None
    totale = prevue if prevue is not None else duree_au_rythme(t)
    if totale is None:
        return None
    reste = totale - (maintenant - t.debut).total_seconds()
    if reste > 0:
        return f"reste {en_clair(reste)}"
    return f"d'habitude {en_clair(totale)}" if prevue is not None else None
