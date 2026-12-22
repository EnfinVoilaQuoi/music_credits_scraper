"""La tâche, ses états et une exécution passée (PUR : ni base, ni processus).

Une TÂCHE est une demande dans la file : les arguments d'un `python -m src.cli`,
son rang, ses dépendances, ce qu'elle tient (`ressources`). Une EXÉCUTION est un
passage terminé (ou interrompu) : c'est l'historique qui sert aux estimations
de durée et au compte rendu, rempli par le superviseur et par les `lot.log`
de `scripts/lot_runs.py`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class Etat(StrEnum):
    """Le cycle de vie d'une tâche. Les valeurs sont stockées telles quelles."""

    EN_ATTENTE = "en_attente"
    EN_COURS = "en_cours"
    ARRET_DEMANDE = "arret_demande"
    # ── issues ──
    OK = "ok"
    PARTIEL = "partiel"  # code 2 : arrêt demandé ou étape incomplète
    AMBIGU = "ambigu"  # code 3 : artiste Genius ou Deezer ambigu
    EN_HAUSSE = "en_hausse"  # code 4 : complet, mais l'audit de fin monte
    ERREUR = "erreur"  # code 1 ou tout autre code
    DELAI = "delai"  # tué par le délai du run
    FIGEE = "figee"  # tuée par le chien de garde : plus rien ne bougeait
    ARRETEE = "arretee"  # arrêtée à la demande avant d'avoir fini
    ANNULEE = "annulee"  # retirée de la file sans avoir tourné
    BLOQUEE = "bloquee"  # une de ses dépendances a échoué : ne partira jamais seule
    INTERROMPUE = "interrompue"  # en cours quand le superviseur est mort


#: Une tâche qui tourne (le superviseur la suit).
ACTIFS = frozenset({Etat.EN_COURS, Etat.ARRET_DEMANDE})

#: Issues qui laissent la suite de la chaîne partir (une étape PARTIELLE ou en
#: hausse n'empêchait déjà pas `lot_runs` de lancer la suivante).
ISSUES_QUI_LIBERENT = frozenset({Etat.OK, Etat.PARTIEL, Etat.EN_HAUSSE})

#: Toutes les issues : une tâche dans un de ces états ne bougera plus seule.
ISSUES = frozenset(Etat) - ACTIFS - {Etat.EN_ATTENTE}

#: Issues qu'un humain doit regarder (badge « à regarder » des clients).
A_REGARDER = frozenset(
    {
        Etat.AMBIGU,
        Etat.EN_HAUSSE,
        Etat.ERREUR,
        Etat.DELAI,
        Etat.FIGEE,
        Etat.INTERROMPUE,
        Etat.BLOQUEE,
    }
)

#: Codes de sortie de `src.cli` (`cli.COMPLET`…) → issue.
_ISSUE_DU_CODE = {0: Etat.OK, 2: Etat.PARTIEL, 3: Etat.AMBIGU, 4: Etat.EN_HAUSSE}


def issue_du_code(code: int) -> Etat:
    """L'issue d'un run d'après le code de sortie de `src.cli` ; un code inconnu
    (1, plantage Windows 3221225794, tué 143…) est une erreur."""
    return _ISSUE_DU_CODE.get(code, Etat.ERREUR)


class Origine(StrEnum):
    """Qui a mis la tâche en file."""

    MANUELLE = "manuelle"
    PLANIFICATION = "planification"
    REGLE = "regle"  # rattrapage généré (audit, nouveautés…)
    LOT = "lot"  # importée d'un fichier de lot


@dataclass(frozen=True)
class Tache:
    """Une demande de la file. `id` vaut None tant qu'elle n'est pas stockée.

    `rang` ordonne la file (un réel : déplacer une tâche entre deux autres ne
    renumérote rien) ; `priorite` passe avant le rang (plus haut d'abord) ;
    `pas_avant` la retient jusqu'à son heure (planification) ; `depend_de` la
    retient tant que ces tâches n'ont pas fini (`ISSUES_QUI_LIBERENT`)."""

    args: tuple[str, ...]
    titre: str
    etat: Etat = Etat.EN_ATTENTE
    id: int | None = None
    rang: float = 0.0
    priorite: int = 0
    origine: Origine = Origine.MANUELLE
    cree_le: datetime | None = None
    pas_avant: datetime | None = None
    depend_de: tuple[int, ...] = ()
    ressources: frozenset[str] = field(default_factory=frozenset)
    groupe: str | None = None
    commit: str | None = None
    fenetre: str | None = None  # « 23:00-07:00 » : ne part que dans ces heures
    # ── suivi (posé par le superviseur, la progression par le run lui-même) ──
    debut: datetime | None = None
    fin: datetime | None = None
    pid: int | None = None
    journal: str | None = None
    code: int | None = None
    courant: int = 0
    total: int = 0
    libelle: str = ""
    etape: str = ""
    progression_le: datetime | None = None

    @property
    def active(self) -> bool:
        return self.etat in ACTIFS

    @property
    def finie(self) -> bool:
        return self.etat in ISSUES


@dataclass(frozen=True)
class Execution:
    """Un passage d'une commande : sa durée et son issue.

    `fin` vaut None pour un run commencé dont on n'a jamais vu la fin (lot tué,
    machine éteinte) : l'issue est alors `INTERROMPUE`. `source` dit d'où vient
    la ligne (« superviseur », « lot_log ») ; `groupe` est le lot (nom de son
    dossier de journaux) ou la session du superviseur."""

    args: tuple[str, ...]
    debut: datetime
    issue: Etat
    fin: datetime | None = None
    code: int | None = None
    tache_id: int | None = None
    commit: str | None = None
    journal: str | None = None
    source: str = "superviseur"
    groupe: str | None = None
    id: int | None = None

    @property
    def duree_s(self) -> float | None:
        if self.fin is None:
            return None
        return (self.fin - self.debut).total_seconds()

    @property
    def commande(self) -> str:
        """La sous-commande (`cycle`, `credits`…), clé des estimations."""
        return self.args[0] if self.args else ""


def artiste_de(tache: Tache | Execution) -> str | None:
    """Le nom d'artiste d'une commande `src.cli` (« credits X … », « certifs
    search X »), None pour une tâche sans artiste (fin de run, MàJ certifs)."""
    args = list(tache.args)
    if args[:1] == ["certifs"]:
        return args[2] if len(args) > 2 and args[1] in ("search", "apply") else None
    if args[:2] == ["artiste", "add"]:
        return args[2] if len(args) > 2 else None
    if args[:1] in (["fin-de-run"], ["taches"], ["audit"], ["veille"]) or len(args) < 2:
        return None
    return args[1]
