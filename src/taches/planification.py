"""Les PLANIFICATIONS : une commande `src.cli` qui revient tous les N jours, dans
une fenêtre horaire si on veut (P4 du gestionnaire). PUR.

- Le superviseur vit dans l'app (décision utilisateur 2026-12-18) : une échéance
  passée pendant qu'elle était fermée donne UNE occurrence, jamais une par jour
  manqué.
- Échue au lancement, elle attend le « Lancer » du bandeau, sauf si elle est
  AUTOMATIQUE ; une tâche à fenêtre attend sa fenêtre dans les deux cas.
- Rien n'est planifié d'office : les `RECETTES` se proposent, l'utilisateur les
  active.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, time, timedelta

_FENETRE = re.compile(r"^\s*(\d{1,2})(?:[:h](\d{2})?)?\s*-\s*(\d{1,2})(?:[:h](\d{2})?)?\s*$")


def normaliser_fenetre(texte: str | None) -> str | None:
    """« 23h-7h », « 23-7:30 » → « 23:00-07:30 » ; vide → None ; illisible → ValueError."""
    if not (texte or "").strip():
        return None
    m = _FENETRE.match(texte)
    if m is None:
        raise ValueError(f"fenêtre illisible : {texte!r} (attendu « 23:00-07:00 »)")
    debut = time(int(m[1]), int(m[2] or 0))
    fin = time(int(m[3]), int(m[4] or 0))
    if debut == fin:
        raise ValueError(f"fenêtre vide : {texte!r}")
    return f"{debut:%H:%M}-{fin:%H:%M}"


def dans_la_fenetre(fenetre: str | None, quand: datetime) -> bool:
    """La tâche peut-elle PARTIR à cette heure ? (commencée, elle va au bout.)"""
    if fenetre is None:
        return True
    debut, fin = (time.fromisoformat(x) for x in fenetre.split("-"))
    if debut < fin:
        return debut <= quand.time() < fin
    return quand.time() >= debut or quand.time() < fin  # à cheval sur minuit


def prochaine_ouverture(fenetre: str, quand: datetime) -> datetime:
    """La prochaine fois que la fenêtre s'ouvre, après `quand`."""
    debut = time.fromisoformat(fenetre.split("-")[0])
    ouverture = datetime.combine(quand.date(), debut)
    return ouverture if ouverture > quand else ouverture + timedelta(days=1)


@dataclass(frozen=True)
class Planification:
    args: tuple[str, ...]
    titre: str
    cadence_j: int
    fenetre: str | None = None
    auto: bool = False
    active: bool = True
    derniere: datetime | None = None
    id: int | None = None


def echue(p: Planification, maintenant: datetime) -> bool:
    """Au jour près : une app ouverte à 9 h puis à 8 h 30 ne saute pas un jour."""
    if not p.active:
        return False
    if p.derniere is None:
        return True
    return (maintenant.date() - p.derniere.date()).days >= p.cadence_j


def a_confirmer(planifs: Iterable[Planification], maintenant: datetime) -> list[Planification]:
    """Celles que le bandeau montre au lancement : échues, non automatiques, et qui
    partiraient tout de suite."""
    return [
        p
        for p in planifs
        if echue(p, maintenant) and not p.auto and dans_la_fenetre(p.fenetre, maintenant)
    ]


#: Proposées, inactives tant que l'utilisateur ne les active pas.
RECETTES = (
    Planification(
        ("veille", "certifs"), "Bases de certifs : mise à jour quand elles ont 30 jours", 1
    ),
    Planification(
        ("veille", "nouveautes"), "Nouveaux titres Genius : discographie des artistes concernés", 7
    ),
    Planification(("veille", "audit"), "Rattrapages ciblés de l'audit", 7),
)
