"""Les runs CIBLÉS des nouveaux morceaux, à leur sortie (décisions utilisateur
2026-12-20). PUR, sauf `mettre_en_file` qui écrit dans `taches.db`.

- Un premier passage le LENDEMAIN de la sortie, un second QUATRE jours après :
  crédits Genius et streams arrivent souvent plus tard. Le second ne traite que
  ce qui manque encore (aucune étape ne force).
- Déjà sorti : le premier passage part tout de suite.
- Date réduite au mois ou à l'année : la fin de la période. Aucune date : rien
  d'automatique, la fiche est dite « à dater » (compteur « Date » de la table).
- Un passage à venir est une tâche `sorties`, retenue jusqu'à son jour
  (`pas_avant`) : elle RELIT les dates en partant, replanifie ce qui a été
  repoussé et met en file les étapes ciblées des autres. Une seule par artiste,
  par jour et par passage.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from src.taches.client import mettre_en_file as ajouter
from src.taches.modele import Etat, Origine
from src.taches.stockage import Stockage
from src.utils.dates import normaliser_observation

COMMANDE = "sorties"
#: Jours après la sortie, par passage.
DELAIS = {1: 1, 2: 4}
#: Ce qu'un morceau neuf demande (la discographie vient de le créer).
ETAPES = ("identite", "credits", "enrich", "streams")


def fin_de_periode(date: str | None) -> datetime | None:
    """« 2027-01-15 » → ce jour ; « 2027-01 » → le 31 ; « 2027 » → le 31/12."""
    canonique = normaliser_observation(date)
    if canonique is None:
        return None
    morceaux = [int(x) for x in canonique.split("-")]
    annee = morceaux[0]
    mois = morceaux[1] if len(morceaux) > 1 else 12
    jour = morceaux[2] if len(morceaux) > 2 else calendar.monthrange(annee, mois)[1]
    return datetime(annee, mois, jour)


def moment(sortie: datetime, passage: int) -> datetime:
    return sortie + timedelta(days=DELAIS[passage])


@dataclass
class Plan:
    #: Fiches à traiter tout de suite.
    maintenant: list[int] = field(default_factory=list)
    #: (jour, passage) → fiches.
    plus_tard: dict[tuple[datetime, int], list[int]] = field(
        default_factory=lambda: defaultdict(list)
    )
    a_dater: list[int] = field(default_factory=list)


def planifier(
    dates: Mapping[int, str | None],
    quand: datetime,
    *,
    passage: int = 1,
    deja_traites: bool = False,
) -> Plan:
    """PUR. `deja_traites` : un cycle vient de faire toutes les étapes, un morceau
    sorti n'a plus besoin de son premier passage."""
    plan = Plan()
    for fiche, date in dates.items():
        sortie = fin_de_periode(date)
        if sortie is None:
            plan.a_dater.append(fiche)
            continue
        if moment(sortie, passage) > quand:
            plan.plus_tard[moment(sortie, passage), passage].append(fiche)
            continue
        if not deja_traites:
            plan.maintenant.append(fiche)
        if passage == 1 and moment(sortie, 2) > quand:
            plan.plus_tard[moment(sortie, 2), 2].append(fiche)
    return plan


def deja_planifiees(stockage: Stockage, nom: str) -> set[int]:
    """Les fiches de l'artiste qu'une tâche `sorties` attend déjà."""
    return {
        int(i)
        for t in stockage.lister([Etat.EN_ATTENTE])
        if t.args[:2] == (COMMANDE, nom)
        for i in t.args[3].split(",")
    }


def _ids(fiches: Iterable[int]) -> str:
    return ",".join(str(i) for i in sorted(set(fiches)))


def _titre(nom: str, passage: int, n: int) -> str:
    quoi = "1 morceau" if n == 1 else f"{n} morceaux"
    return f"Sortie — {nom} ({quoi}, {'1er' if passage == 1 else '2e'} passage)"


def _planifier_un_passage(
    stockage: Stockage,
    nom: str,
    jour: datetime,
    passage: int,
    fiches: list[int],
    ecrire: Callable[[str], None],
) -> None:
    for t in stockage.lister([Etat.EN_ATTENTE]):
        if t.args[:2] == (COMMANDE, nom) and t.pas_avant == jour and t.args[5] == str(passage):
            fiches = [*fiches, *(int(i) for i in t.args[3].split(","))]
            args = (COMMANDE, nom, "--fiches", _ids(fiches), "--passage", str(passage))
            stockage.redefinir(t.id, args, _titre(nom, passage, len(set(fiches))))
            ecrire(f"= #{t.id} complétée : {_titre(nom, passage, len(set(fiches)))}")
            return
    ajouter(
        stockage,
        [COMMANDE, nom, "--fiches", _ids(fiches), "--passage", str(passage)],
        titre=_titre(nom, passage, len(set(fiches))),
        pas_avant=jour,
        origine=Origine.REGLE,
        ecrire=lambda ligne: ecrire(f"{ligne} — le {jour:%d/%m/%Y}"),
    )


def mettre_en_file(
    stockage: Stockage, nom: str, plan: Plan, ecrire: Callable[[str], None] = print
) -> None:
    if plan.maintenant:
        for etape in ETAPES:
            args = [etape, nom, "--fiches", _ids(plan.maintenant)]
            if etape != "streams":  # ses compteurs se relisent toujours
                # « Pas encore là », constaté avant la sortie ou au premier
                # passage, tairait la donnée 30 jours.
                args.append("--sans-delais")
            ajouter(stockage, args, origine=Origine.REGLE, ecrire=ecrire)
    for (jour, passage), fiches in sorted(plan.plus_tard.items()):
        _planifier_un_passage(stockage, nom, jour, passage, fiches, ecrire)
