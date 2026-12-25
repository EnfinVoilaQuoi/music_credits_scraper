"""Le SUPERVISEUR : prend les tâches de la file et lance chacune en
sous-processus (`python -m src.cli …`), sous les gardes des lots.

Il vit dans l'app SEULEMENT (décision utilisateur 2026-12-18) : la GUI Qt
l'héberge, ou `python -m src.cli taches servir` en terminal ; app fermée, rien
ne tourne. Un seul superviseur à la fois (`Verrou`).

Chaque tour (`tour`, toutes les `intervalle_s`) :
1. suit les runs en cours : fini → issue d'après le code de sortie ; sinon chien
   de garde (DÉLAI, GEL) qui tue l'arbre ;
2. sort de la file les tâches BLOQUÉES (une dépendance a échoué) ;
3. lance ce que l'ordonnanceur choisit — jamais un écrivain si un autre
   processus du projet tient la base ; la première tâche d'une SESSION fige le
   code (worktree détaché), et son premier écrivain attend le contrôle des
   verdicts puis une sauvegarde de la base ;
4. file vide après au moins un run : met en file la fin de run (`fin-de-run`,
   une fois par lot) ; puis, inactif, retire le code figé.

Les clients ne parlent au superviseur que par `taches.db` : ajouter, déplacer,
annuler (état ANNULEE), arrêter (état ARRET_DEMANDE, lu par le run). Chaque
session écrit aussi un `lot.log` au format de `scripts/lot_runs.py` (DÉBUT / FIN),
lu par les notes et par `historique_lots`.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import IO, Protocol

from src.persistence.ecrivain import VerrouFichier
from src.taches import budget, gardes, lien_run
from src.taches.modele import (
    ACTIFS,
    ISSUES,
    Etat,
    Execution,
    Origine,
    Tache,
    artiste_de,
    issue_du_code,
)
from src.taches.ordonnanceur import choisir, ordre_de_file
from src.taches.ressources import ECRITURE, ressources_de
from src.taches.stockage import Stockage, battre
from src.utils.database_backup import SauvegardeImpossible

logger = logging.getLogger(__name__)

TITRE_FIN_DE_RUN = "Fin de run (décisions, brut, sauvegardes hors disque)"


class Processus(Protocol):
    pid: int
    returncode: int | None

    def poll(self) -> int | None: ...


def lancer_popen(cmd: Sequence[str], cwd: Path, env: dict[str, str], sortie: IO) -> Processus:
    return subprocess.Popen(list(cmd), cwd=cwd, env=env, stdout=sortie, stderr=subprocess.STDOUT)


class Fermeture(StrEnum):
    APRES_COURANTE = "apres_courante"  # plus rien de nouveau, les runs vont au bout
    MAINTENANT = "maintenant"  # arrêt propre demandé aux runs (entre deux morceaux)


#: L'app et `taches servir` : une sauvegarde d'avant lot par demi-journée.
SAUVEGARDE_RECENTE_S = 12 * 3600.0


@dataclass
class Reglages:
    racine: Path  # le dépôt (son `data/`, son `.env`)
    delai_s: float = 120 * 60
    gel_s: float = 20 * 60
    intervalle_s: float = 2.0
    figer: bool = True  # False = le code vivant du dépôt (`--code .` des lots)
    controler_verdicts: bool = True
    anti_veille: bool = True
    #: Une sauvegarde d'avant lot plus jeune suffit (0 : une par session). L'app ouvre
    #: une session par clic : ~215 Mo chacune, gardés 30 jours.
    sauvegarde_recente_s: float = 0.0
    code: Path | None = None  # un code déjà prêt (`--code <dossier>` des lots) : ni figé, ni retiré
    sortie: Path | None = None  # dossier des journaux d'une session (défaut data/logs/lots/<date>)
    budget_genius: bool = False  # retient les discographies quand le quota est épuisé
    planifier: bool = False  # met en file les planifications échues (l'app, `taches servir`)
    arreter_si_fige: bool = False  # un run figé ou hors délai ferme le superviseur

    @property
    def data(self) -> Path:
        return self.racine / "data"


@dataclass
class _Suivi:
    tache: Tache
    proc: Processus
    debut: float
    debut_dt: datetime
    journal: Path


@dataclass
class Dependances:
    """Tout ce qui touche le système, injectable (tests)."""

    lancer: Callable[[Sequence[str], Path, dict[str, str], IO], Processus] = lancer_popen
    horloge: Callable[[], float] = time.time
    maintenant: Callable[[], datetime] = datetime.now
    processus: Callable[[], list[tuple[int, str]]] = gardes.processus_python
    lanceurs: Callable[[int], set[int]] = gardes.lanceurs
    descendants: Callable[[int], set[int]] = gardes.descendants
    tuer: Callable[[int], set[int]] = gardes.tuer_arbre
    vivant: Callable[[int | None], bool] = gardes.vivant
    activite: Callable[[Path, Path], float] | None = None  # (data, journal) → date
    figer: Callable[[Path, str], tuple[Path, str]] = gardes.figer_le_code
    retirer: Callable[[Path, Path], str | None] = gardes.retirer_le_code_fige
    nettoyer: Callable[[Path], list[str]] = gardes.retirer_les_figes_abandonnes
    hors_du_fige: Callable[[Path], list[str]] = gardes.modifications_hors_du_fige
    controler: Callable[[Path, list[str] | None, Callable[[], bool]], str | None] = (
        gardes.controler_verdicts
    )
    sauvegarder: Callable[[Path, float], str | None] = gardes.sauvegarder_avant_lot
    anti_veille: Callable[[bool], None] = gardes.anti_veille
    navigateur: Callable[[], str | None] = gardes.avertissement_navigateur
    budget: Callable[[Path, datetime], str | None] = budget.raison_d_attendre
    python: str = field(default_factory=lambda: sys.executable)


class Superviseur:
    def __init__(self, stockage: Stockage, reglages: Reglages, dep: Dependances | None = None):
        self.stockage = stockage
        self.r = reglages
        self.dep = dep or Dependances()
        self.pid = os.getpid()
        self.depuis: datetime | None = None
        self.suivis: dict[int, _Suivi] = {}
        self.tues: set[int] = set()
        self.session: str | None = None
        self.sortie: Path | None = None
        self.code: Path | None = None
        self.fige: Path | None = None
        self.commit: str | None = None
        self.n = 0
        self.fin_due = False
        self.refus: str | None = None
        self.code_refus = 0  # 2 : code refusé, à figer, ou base à sauvegarder ; 4 : verdicts
        self.base_controlee = False
        self.base_sauvegardee = False
        self.artistes_controles: set[str] = set()
        self.lances: list[tuple[str, ...]] = []  # de la session, pour le fichier ARRET
        self.fermeture: Fermeture | None = None
        #: File RETENUE : les runs en cours sont suivis, rien de nouveau ne part
        #: (bandeau de rattrapage de la GUI : « Plus tard »).
        self.retenue = False
        #: « Arrêter après celle-ci » : rien de placé après elle ne part, puis la
        #: file est retenue quand elle a fini.
        self.arret_apres: int | None = None
        self._budget: tuple[float, str | None] = (float("-inf"), None)
        self.message = ""
        #: Vrai = lâcher le contrôle des verdicts en cours (l'hôte : on ferme).
        self.interrompre: Callable[[], bool] = lambda: False
        self._veille_bloquee = False

    # ── cycle de vie ──
    def demarrer(self) -> list[Tache]:
        """Reprise : une tâche restée « en cours » d'un superviseur mort est
        INTERROMPUE (son run, s'il vit encore, n'est pas le nôtre : il bloque les
        écrivains tant qu'il tient la base). Rend les tâches interrompues. Celle dont
        l'arrêt était demandé est ARRÊTÉE, pas à rattraper (2026-12-22)."""
        self.depuis = self.dep.maintenant()
        interrompues = []
        for t in self.stockage.lister(ACTIFS):
            orphelin = self.dep.vivant(t.pid)
            voulu = t.etat is Etat.ARRET_DEMANDE
            etat = Etat.ARRETEE if voulu else Etat.INTERROMPUE
            self.stockage.changer_etat(t.id, etat, fin=self.dep.maintenant())
            if t.debut is not None:
                self.stockage.noter_execution(
                    Execution(
                        t.args,
                        t.debut,
                        Etat.INTERROMPUE,
                        tache_id=t.id,
                        journal=t.journal,
                        commit=t.commit,
                    )
                )
            logger.warning(
                f"Tâche {t.id} « {t.titre} » {etat.value}"
                + (f" (son run, PID {t.pid}, tourne encore)" if orphelin else "")
            )
            if not voulu:
                interrompues.append(t)
        self._battre()
        return interrompues

    def fermer(self, mode: Fermeture) -> None:
        """Demande de fermeture : plus rien de nouveau ; `MAINTENANT` demande aussi
        l'arrêt propre des runs en cours."""
        self.fermeture = mode
        if mode is Fermeture.MAINTENANT:
            for tache_id in self.suivis:
                self.stockage.changer_etat(tache_id, Etat.ARRET_DEMANDE)

    def reessayer(self) -> None:
        """Lève un refus (code, verdicts) : le prochain tour retente, contrôle
        compris — pour l'hôte de la GUI, qui ne s'arrête pas sur un refus."""
        self.refus = None
        self.code_refus = 0
        self._oublier_les_controles()

    @property
    def inactif(self) -> bool:
        return not self.suivis

    # ── un tour ──
    def tour(self) -> None:
        self._suivre()
        self._voir_arret_apres()
        if self.fermeture is None and self.sortie is not None:
            self._lire_arret()
        if self.fermeture is None and self.r.planifier:
            self._echoir()
        if self.fermeture is None and not self.retenue:
            self._lancer_ce_qui_peut_partir()
        self._finir_la_session_si_vide()
        self._veille(bool(self.suivis))
        self._battre()

    def _voir_arret_apres(self) -> None:
        if self.arret_apres is None:
            return
        etat = self.stockage.etat(self.arret_apres)
        if etat is None or etat in ISSUES:
            self.arret_apres = None
            self.retenue = True

    def _retenir(self, taches: list[Tache]) -> Callable[[Tache], str | None]:
        """Pourquoi une tâche prête attend quand même : après l'arrêt demandé, ou
        quota Genius (relu au plus une fois par minute)."""
        borne = next((t for t in taches if t.id == self.arret_apres), None)
        quota = None
        if self.r.budget_genius:
            lu, quota = self._budget
            if self.dep.horloge() - lu >= 60:
                quota = self.dep.budget(self.r.data / "music_credits.db", self.dep.maintenant())
                self._budget = (self.dep.horloge(), quota)

        def raison(t: Tache) -> str | None:
            if borne is not None and (borne.active or ordre_de_file(t) > ordre_de_file(borne)):
                return f"arrêt demandé après #{borne.id}"
            return quota if quota and budget.consomme(t.args) else None

        return raison

    def _echoir(self) -> None:
        from src.taches.client import echoir  # le client importe le superviseur

        echoir(self.stockage, self.dep.maintenant(), ecrire=logger.info)

    def _battre(self) -> None:
        battre(self.stockage, self.pid, self.depuis, self.refus or self.message)

    def _veille(self, active: bool) -> None:
        if self.r.anti_veille and active != self._veille_bloquee:
            self.dep.anti_veille(active)
            self._veille_bloquee = active

    def _activite(self, tache: Tache, journal: Path) -> float:
        if self.dep.activite is not None:
            return self.dep.activite(self.r.data, journal)
        if tache.args[:1] == ("certifs",) and ECRITURE not in tache.ressources:
            # La base et le brut bougent pour le run d'à côté, pas pour elle.
            return gardes.derniere_activite([journal])
        return gardes.derniere_activite(gardes.a_surveiller(self.r.data, journal))

    def _suivre(self) -> None:
        for tache_id, suivi in list(self.suivis.items()):
            code = suivi.proc.poll()
            if code is not None:
                etat = self.stockage.etat(tache_id)
                issue = issue_du_code(code)
                if etat is Etat.ARRET_DEMANDE and issue is Etat.PARTIEL:
                    issue = Etat.ARRETEE
                self._finir(suivi, issue, code)
                continue
            statut = gardes.verdict(
                self.dep.horloge(),
                suivi.debut,
                self._activite(suivi.tache, suivi.journal),
                self.r.delai_s,
                self.r.gel_s,
            )
            if statut:
                self.tues |= self.dep.tuer(suivi.proc.pid)
                suivi.proc.poll()  # relève la fin : un Popen tué jamais relevé reste « en cours »
                self._finir(suivi, Etat.DELAI if statut == gardes.DELAI else Etat.FIGEE, None)

    def _finir(self, suivi: _Suivi, issue: Etat, code: int | None) -> None:
        t = suivi.tache
        del self.suivis[t.id]
        fin = self.dep.maintenant()
        self.stockage.changer_etat(t.id, issue, fin=fin, code=code)
        self.stockage.noter_execution(
            Execution(
                t.args,
                suivi.debut_dt,
                issue,
                fin=fin,
                code=code,
                tache_id=t.id,
                commit=self.commit,
                journal=str(suivi.journal),
                groupe=self.session,
            )
        )
        if issue is Etat.FIGEE:
            statut = gardes.FIGE
        elif issue is Etat.DELAI:
            statut = gardes.DELAI
        else:
            statut = "ok" if code == 0 else f"code {code}"
        duree = (self.dep.horloge() - suivi.debut) / 60
        self._noter(f"FIN ({statut}, {duree:.0f} min) : {' '.join(t.args)}")
        for ligne in gardes.sources_muettes_du_run(suivi.journal):
            self._noter(f"  {ligne}")
        if t.args[:1] != ("fin-de-run",):
            self.fin_due = True
        if issue in (Etat.FIGEE, Etat.DELAI) and self.r.arreter_si_fige and self.fermeture is None:
            self._noter("ARRÊT : run figé ou hors délai (--arreter-si-fige)")
            self.fermer(Fermeture.APRES_COURANTE)

    def _lire_arret(self) -> None:
        """Le fichier `ARRET` du dossier de la session, comme celui des lots : vide,
        plus rien de nouveau ; une ligne, la dernière tâche lancée ; illisible ou
        hors de la file, plus rien non plus. Les tâches non lancées RESTENT en file."""
        file = sorted(self.stockage.lister([Etat.EN_ATTENTE]), key=ordre_de_file)
        suite = [list(t.args) for t in file]
        runs = [list(a) for a in self.lances] + suite
        raison = gardes.arret_demande(
            self.sortie / gardes.FICHIER_ARRET, runs, len(self.lances) + 1
        )
        if raison:
            self._noter(f"ARRÊT : {raison} — {len(suite)} tâche(s) laissée(s) en file")
            self.fermer(Fermeture.APRES_COURANTE)

    def _lancer_ce_qui_peut_partir(self) -> None:
        taches = self.stockage.lister()
        choix = choisir(taches, self.dep.maintenant(), self._retenir(taches))
        for tache, raison in choix.bloquees:
            self.stockage.changer_etat(tache.id, Etat.BLOQUEE)
            logger.warning(f"Tâche {tache.id} « {tache.titre} » {raison}")
        self.message = next((r for _, r in choix.attente if "Genius :" in r), "")
        a_lancer = list(choix.lancer)
        if not a_lancer or self.refus:
            return
        if any(ECRITURE in t.ressources for t in a_lancer):
            processus = self.dep.processus()
            autres = gardes.autres_ecrivains(
                processus,
                {
                    self.pid,
                    *self.dep.lanceurs(self.pid),
                    *self.tues,
                    *(p for s in self.suivis.values() for p in self.dep.descendants(s.proc.pid)),
                },
            )
            if autres:
                self.message = (
                    "attend la fin de ce qui écrit dans la base, lancé hors de la file : "
                    + gardes.decrire(processus, autres)
                )
                a_lancer = [t for t in a_lancer if ECRITURE not in t.ressources]
        if a_lancer and self.session is None and not self._ouvrir_session():
            return
        # Ce qui n'écrit pas la base (MàJ des certifs, fin de run) n'attend pas le
        # contrôle des verdicts, qui dure de 20 s à 8 min.
        ecrivains = [t for t in a_lancer if ECRITURE in t.ressources]
        for tache in a_lancer:
            if ECRITURE not in tache.ressources:
                self._lancer(tache)
        if ecrivains and self._verdicts_a_jour(ecrivains) and self._base_sauvegardee():
            for tache in ecrivains:
                self._lancer(tache)

    def _ouvrir_session(self) -> bool:
        self.session = f"{self.dep.maintenant():%Y%m%d_%H%M%S}"
        self.sortie = self.r.sortie or self.r.data / "logs" / "lots" / self.session
        self.sortie.mkdir(parents=True, exist_ok=True)
        self.n = 0
        self.lances = []
        try:
            if self.r.code is not None:
                self.code = self.r.code.resolve()
                vivant = self.code == self.r.racine.resolve()
                self._noter(f"CODE : {'le code vivant du dépôt' if vivant else self.code}")
            elif self.r.figer:
                self._retirer_les_figes_abandonnes()
                hors = self.dep.hors_du_fige(self.r.racine)
                self.fige, self.commit = self.dep.figer(self.r.racine, f"lot-{self.session}")
                self.code = self.fige
                if hors:
                    self._noter(f"⚠ Non commité, absent du code figé : {', '.join(hors)}")
                self._noter(f"CODE : figé au commit {self.commit[:10]} ({self.fige})")
            else:
                self.code = self.r.racine
                self._noter("CODE : le code vivant du dépôt")
        except (subprocess.CalledProcessError, OSError) as exc:
            return self._refuser(f"impossible de figer le code ({exc})", 2)
        refus = gardes.refus_du_code(self.code, self.r.racine)
        if refus:
            return self._refuser(refus, 2)
        navigateur = self.dep.navigateur()
        if navigateur:
            self._noter(f"⚠ Navigateur : {navigateur}")
        self._noter(f"Pour arrêter : {self.sortie / gardes.FICHIER_ARRET}")
        return True

    def _retirer_les_figes_abandonnes(self) -> None:
        """Le superviseur est seul (verrou de la file), mais un run orphelin d'une
        session tuée peut vivre encore dans son code figé : on attend qu'il finisse."""
        miens = {self.pid, *self.dep.lanceurs(self.pid)}
        if not gardes.autres_ecrivains(self.dep.processus(), miens):
            for dit in self.dep.nettoyer(self.r.racine):
                self._noter(f"Code figé d'une session interrompue : {dit}")

    def _verdicts_a_jour(self, a_lancer: list[Tache]) -> bool:
        """Avant un écrivain (jamais quand un autre écrivain tient la base : le
        contrôle, qui écrit puis annule, l'attendrait) : `rematerialiser.py` à
        blanc ne doit rien changer (règle des lots, code 4). Seules comptent les
        fiches que l'audit de fin de run jugera, celles de l'ARTISTE : toute la
        base (8 à 10 min) faisait attendre un run de 3 fiches (2026-12-22). Les
        artistes en attente sont contrôlés du même coup, une fois par session :
        un lot est refusé avant de partir, pas au milieu. Une tâche sans artiste
        (MàJ des certifs) contrôle toute la base."""
        if self.base_controlee or not self.r.controler_verdicts:
            return True
        noms: list[str] | None = None
        if all(artiste_de(t) for t in a_lancer):
            attente = [
                t for t in self.stockage.lister([Etat.EN_ATTENTE]) if ECRITURE in t.ressources
            ]
            tous = {n for t in (*a_lancer, *attente) if (n := artiste_de(t))}
            noms = sorted(tous - self.artistes_controles)
            if not {artiste_de(t) for t in a_lancer} - self.artistes_controles:
                return True
        qui = "toute la base" if noms is None else ", ".join(noms[:3]) + ("…" * (len(noms) > 3))
        dit = self.message
        self.message = f"contrôle des verdicts ({qui})…"
        self._battre()
        try:
            refus = self.dep.controler(self.code, noms, self.interrompre)
        except gardes.ControleInterrompu:
            self._noter("Contrôle des verdicts interrompu : on ferme")
            return False
        finally:
            self.message = dit
        if refus:
            return self._refuser(refus, 4)
        if noms is None:
            self.base_controlee = True
        else:
            self.artistes_controles.update(noms)
        return True

    def _base_sauvegardee(self) -> bool:
        """Une fois par session, avant son premier écrivain : sans copie, rien ne part."""
        if self.base_sauvegardee:
            return True
        dit = self.message
        self.message = "sauvegarde de la base…"
        self._battre()
        try:
            copie = self.dep.sauvegarder(self.r.racine, self.r.sauvegarde_recente_s)
        except SauvegardeImpossible as exc:
            return self._refuser(str(exc), 2)
        finally:
            self.message = dit
        if copie:
            self._noter(f"SAUVEGARDE : {copie}")
        self.base_sauvegardee = True
        return not self.interrompre()  # on a fermé pendant la copie : rien ne part

    def _oublier_les_controles(self) -> None:
        self.base_controlee = False
        self.artistes_controles.clear()

    def _refuser(self, raison: str, code: int) -> bool:
        self.refus = f"rien n'est lancé : {raison}"
        self.code_refus = code
        self._noter(f"ARRÊT : {raison}")
        logger.error(self.refus)
        return False

    def _lancer(self, tache: Tache) -> None:
        # Relue : le contrôle des verdicts et la sauvegarde ont pris des minutes. Une
        # tâche annulée entre-temps partait quand même, et des fiches ajoutées à une
        # tâche en attente n'étaient jamais faites (R2, 2026-12-25).
        tache = self.stockage.tache(tache.id)
        if tache.etat is not Etat.EN_ATTENTE or self.retenue:
            return
        self.n += 1
        journal = self.sortie / gardes.nom_de_journal(self.n, tache.args)
        env = {
            # Borne du défi Cloudflare ; « 0 » dans l'environnement (quelqu'un reste
            # devant l'écran) l'emporte, comme dans les lots.
            "FENETRE_VISIBLE_MAX_S": str(gardes.FENETRE_VISIBLE_MAX_S),
            **gardes.environnement_du_code(self.code),
            lien_run.ENV_TACHE: str(tache.id),
            lien_run.ENV_BASE: str(self.stockage.chemin),
            lien_run.ENV_FIN_DE_RUN: lien_run.FIN_DIFFEREE,
        }
        cmd = [self.dep.python, "-m", "src.cli", *gardes.sans_marque(tache.args)]
        self._noter(f"DÉBUT : {' '.join(tache.args)}")
        if tache.args[:1] != ("fin-de-run",):
            self.lances.append(tuple(tache.args))
        with journal.open("w", encoding="utf-8") as sortie:
            proc = self.dep.lancer(cmd, self.code, env, sortie)
        debut = self.dep.maintenant()
        tache = self.stockage.changer_etat(
            tache.id,
            Etat.EN_COURS,
            debut=debut,
            pid=proc.pid,
            journal=str(journal),
            commit=self.commit,
        )
        self.suivis[tache.id] = _Suivi(tache, proc, self.dep.horloge(), debut, journal)

    def _finir_la_session_si_vide(self) -> None:
        if self.suivis or self.session is None:
            return
        en_attente = self.stockage.lister([Etat.EN_ATTENTE])
        retenir = self._retenir(en_attente)
        pretes = (
            choisir(en_attente, self.dep.maintenant(), retenir).lancer if not self.refus else ()
        )
        if pretes and self.fermeture is None:
            return
        if self.fin_due and self.code is not None:
            self.fin_due = False
            tache = self.stockage.ajouter(
                Tache(
                    args=("fin-de-run",),
                    titre=TITRE_FIN_DE_RUN,
                    origine=Origine.REGLE,
                    ressources=ressources_de(("fin-de-run",)),
                    priorite=1,
                    groupe=self.session,
                )
            )
            self._lancer(tache)  # même pendant une fermeture : la fin d'un lot se fait
            return
        self._retirer_le_fige()
        self._noter("LOT TERMINÉ")
        self.session = self.sortie = self.code = self.fige = self.commit = None
        self.base_sauvegardee = False
        self._oublier_les_controles()

    def _noter(self, texte: str) -> None:
        ligne = f"=== {self.dep.maintenant():%Y-%m-%d %H:%M:%S} {texte}"
        logger.info(ligne)
        if self.sortie is not None:
            with (self.sortie / "lot.log").open("a", encoding="utf-8") as f:
                f.write(ligne + "\n")

    # ── la boucle ──
    def servir(
        self,
        *,
        jusqu_a_vide: bool = False,
        dormir: Callable[[float], None] = time.sleep,
    ) -> None:
        """Tours jusqu'à la fermeture (runs finis), ou jusqu'à la file vide."""
        self.demarrer()
        try:
            while True:
                self.tour()
                if self.inactif and self.session is None:
                    if self.fermeture is not None:
                        break
                    if jusqu_a_vide and not self._reste_a_faire():
                        break
                dormir(self.r.intervalle_s)
        except BaseException:
            self._abandonner()
            raise
        finally:
            self._veille(False)

    def _retirer_le_fige(self) -> None:
        if self.fige is not None:
            reste = self.dep.retirer(self.r.racine, self.fige)
            if reste:
                logger.warning(reste)
            self.fige = None

    def _abandonner(self) -> None:
        """Sortie brute (troisième Ctrl-C, exception) : les runs sont tués — ils
        tournent sur le code figé, qui est retiré — et restent `en_cours` ; le
        prochain démarrage les dira interrompus."""
        for suivi in list(self.suivis.values()):
            self.dep.tuer(suivi.proc.pid)
            suivi.proc.poll()
        if self.suivis or self.session is not None:
            self._noter("INTERROMPU : sortie brute du superviseur")
        self._retirer_le_fige()

    def _reste_a_faire(self) -> bool:
        if self.refus:
            return False
        return bool(choisir(self.stockage.lister(), self.dep.maintenant()).lancer)


class SuperviseurDejaLance(RuntimeError):
    pass


class Verrou(VerrouFichier):
    """Un seul superviseur par `taches.db` : verrou d'OS sur un fichier voisin,
    rendu par l'OS si le processus meurt."""

    def __init__(self, base: Path) -> None:
        super().__init__(Path(base).with_suffix(".superviseur.lock"))

    def prendre(self) -> None:
        if not super().prendre():
            raise SuperviseurDejaLance(f"un superviseur tient déjà {self.chemin}")

    def __enter__(self) -> Verrou:
        self.prendre()
        return self

    def __exit__(self, *exc) -> None:
        self.rendre()
