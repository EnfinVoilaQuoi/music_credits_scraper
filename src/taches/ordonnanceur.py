"""Quelles tâches de la file lancer MAINTENANT (PUR).

Règles, dans l'ordre :
1. La file se lit par priorité (la plus haute d'abord), puis par rang, puis par
   numéro : c'est l'ordre que l'utilisateur voit et déplace.
2. Une tâche planifiée attend son heure (`pas_avant`) et sa fenêtre horaire ;
   partie avant la fin de la fenêtre, elle va au bout.
3. Une tâche attend la FIN de ses dépendances ; si l'une a échoué (issue hors de
   `ISSUES_QUI_LIBERENT`), elle est BLOQUÉE : rendue à part, avec sa raison, pour
   que le superviseur la sorte de la file au lieu de l'attendre à vie.
4. Une tâche part si aucune de ses ressources n'est tenue par une tâche en cours
   NI RÉSERVÉE par une tâche prête placée avant elle. La réservation garde l'ordre
   de la file entre tâches qui se disputent une ressource (l'écriture : la file
   reste « à la suite ») et ne laisse doubler que ce qui ne gêne personne.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime

from src.taches.modele import ISSUES_QUI_LIBERENT, Etat, Tache
from src.taches.planification import dans_la_fenetre


@dataclass(frozen=True)
class Choix:
    """`lancer` : à démarrer maintenant, dans l'ordre de la file. `bloquees` :
    (tâche, raison) qui n'ont plus de chance de partir. `attente` : (tâche,
    raison) des autres tâches en attente, pour l'affichage."""

    lancer: tuple[Tache, ...] = ()
    bloquees: tuple[tuple[Tache, str], ...] = ()
    attente: tuple[tuple[Tache, str], ...] = field(default=())


def ordre_de_file(tache: Tache) -> tuple:
    """La clé de tri de la file (rendue publique : les clients trient pareil)."""
    return (-tache.priorite, tache.rang, tache.id if tache.id is not None else 0)


def _dependances(tache: Tache, etats: dict[int, Etat]) -> tuple[bool, str | None]:
    """(prête, raison de blocage ou d'attente)."""
    for dep in tache.depend_de:
        etat = etats.get(dep)
        if etat is None:
            return False, f"bloquée : dépend de la tâche {dep}, inconnue"
        if etat in ISSUES_QUI_LIBERENT:
            continue
        if etat in (Etat.EN_ATTENTE, Etat.EN_COURS, Etat.ARRET_DEMANDE):
            return False, f"attend la tâche {dep}"
        return False, f"bloquée : la tâche {dep} a fini en « {etat.value} »"
    return True, None


def choisir(
    taches: Iterable[Tache],
    maintenant: datetime,
    retenir: Callable[[Tache], str | None] = lambda _: None,
) -> Choix:
    """Le choix de l'ordonnanceur sur TOUTES les tâches connues (file, en cours,
    finies : les finies servent aux dépendances). `retenir` : pourquoi une tâche
    attend encore (quota d'une source…) ; elle ne réserve rien, la suite passe."""
    toutes = list(taches)
    etats = {t.id: t.etat for t in toutes if t.id is not None}
    tenues: set[str] = set()
    for t in toutes:
        if t.active:
            tenues |= t.ressources
    reservees: set[str] = set()
    lancer: list[Tache] = []
    bloquees: list[tuple[Tache, str]] = []
    attente: list[tuple[Tache, str]] = []
    for tache in sorted((t for t in toutes if t.etat == Etat.EN_ATTENTE), key=ordre_de_file):
        if tache.pas_avant is not None and tache.pas_avant > maintenant:
            attente.append((tache, f"planifiée à {tache.pas_avant:%d/%m %H:%M}"))
            continue
        if not dans_la_fenetre(tache.fenetre, maintenant):
            attente.append((tache, f"attend sa fenêtre {tache.fenetre}"))
            continue
        if (raison := retenir(tache)) is not None:
            attente.append((tache, raison))
            continue
        prete, raison = _dependances(tache, etats)
        if not prete:
            if raison and raison.startswith("bloquée"):
                bloquees.append((tache, raison))
            else:
                attente.append((tache, raison or "attend"))
            continue
        conflit = tache.ressources & (tenues | reservees)
        if conflit:
            attente.append((tache, "attend : " + ", ".join(sorted(conflit))))
        else:
            lancer.append(tache)
            tenues |= tache.ressources
        # Lancée ou non, elle réserve ses ressources contre celles qui la suivent.
        reservees |= tache.ressources
    return Choix(tuple(lancer), tuple(bloquees), tuple(attente))
