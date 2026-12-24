"""Ce que les VEILLES mettent en file (P4) : la file seulement, pas la base.

`python -m src.cli veille certifs|nouveautes|audit` regarde (services.veille) ce
qui manque, puis appelle ces fonctions. Une demande déjà faite n'est pas refaite
avant un délai (`Stockage.vus`) : un titre Genius que la discographie n'importe
pas, ou une page sans compteur, reviendrait à chaque veille.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import datetime, timedelta

from src.taches.client import mettre_en_file
from src.taches.modele import Etat, Origine, Tache, artiste_de
from src.taches.ordonnanceur import ordre_de_file
from src.taches.stockage import Stockage

#: Avant de redemander un rattrapage resté sans effet.
REPRISE_RATTRAPAGE = timedelta(days=7)
#: Un titre déjà passé par une discographie : elle l'a écarté, ou il y est.
REPRISE_NOUVEAUTE = timedelta(days=90)

Ecrire = Callable[[str], None]


def certifs(stockage: Stockage, sources: Iterable[str], ecrire: Ecrire = print) -> None:
    for source in sources:
        args = ["certifs", "update", source]
        mettre_en_file(
            stockage, args, titre=f"Mise à jour {source}", origine=Origine.REGLE, ecrire=ecrire
        )


def nouveautes(
    stockage: Stockage,
    par_artiste: Mapping[str, Collection[int]],
    maintenant: datetime,
    ecrire: Ecrire = print,
) -> None:
    """{artiste: pages Genius absentes de la base} → sa discographie en mode MàJ,
    dont les fiches créées reçoivent ensuite leurs runs (`taches.sorties`)."""
    deja = stockage.vus("nouveaute", maintenant - REPRISE_NOUVEAUTE)
    for nom, pages in par_artiste.items():
        cles = {f"{nom}:{page}" for page in pages}
        if not cles - deja:
            continue
        mettre_en_file(stockage, ["disco", nom, "--maj"], origine=Origine.REGLE, ecrire=ecrire)
        stockage.noter_vus("nouveaute", cles)


def rattrapages(
    stockage: Stockage,
    a_faire: Mapping[tuple[str, str], Collection[int]],
    maintenant: datetime,
    artistes_en_base: Collection[str],
    ecrire: Ecrire = print,
) -> None:
    """{(étape, artiste): fiches} → un run CIBLÉ chacun, devant les nouveaux artistes
    de la file (règle utilisateur : la base à jour avant de l'agrandir)."""
    deja = stockage.vus("rattrapage", maintenant - REPRISE_RATTRAPAGE)
    ajoutees = []
    for (etape, nom), fiches in sorted(a_faire.items()):
        restent = sorted(f for f in set(fiches) if f"{etape}:{f}" not in deja)
        if not restent:
            continue
        args = [etape, nom, "--fiches", ",".join(map(str, restent))]
        tache = mettre_en_file(
            stockage,
            args,
            titre=f"Rattrapage {etape} — {nom} ({len(restent)} fiche{'s' * (len(restent) > 1)})",
            origine=Origine.REGLE,
            ecrire=ecrire,
        )
        stockage.noter_vus("rattrapage", {f"{etape}:{f}" for f in restent})
        if tache is not None:
            ajoutees.append(tache)
    avancer_devant_les_nouveaux(stockage, ajoutees, artistes_en_base)


def avancer_devant_les_nouveaux(
    stockage: Stockage, taches: Iterable[Tache], artistes_en_base: Collection[str]
) -> None:
    connus = set(artistes_en_base)
    file = sorted(stockage.lister([Etat.EN_ATTENTE]), key=ordre_de_file)
    nouveau = next((t for t in file if (nom := artiste_de(t)) and nom not in connus), None)
    if nouveau is not None:
        for t in taches:
            if ordre_de_file(t) > ordre_de_file(nouveau):
                stockage.deplacer(t.id, nouveau.id)
