"""La FILE des tâches vue de la GUI Qt (P2 du gestionnaire de tâches) : la
fenêtre lit `taches.db`, met en file, annule, arrête, déplace — et HÉBERGE le
superviseur (`taches.hote`) quand aucun autre ne le tient.

Les runs ne tournent plus dans le processus de la GUI : chaque tâche est un
`python -m src.cli …` lancé par le superviseur, avec la même fin de run que la
CLI (audit, décisions, brut, copie hors disque). Fermer l'app arrête le
superviseur hébergé (décision utilisateur 2026-12-18 : il vit dans l'app) ;
un `taches servir` lancé à part fait de la GUI un simple client.

La lecture est périodique (`intervalle_ms`) : la file est petite, la base à
part (`taches.db`, WAL) ne bloque jamais la base des données.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from sqlalchemy.exc import SQLAlchemyError

from src.taches import client, estimation, gardes
from src.taches.modele import ACTIFS, Etat, Execution, Origine, Tache
from src.taches.ordonnanceur import ordre_de_file
from src.taches.planification import a_confirmer, dans_la_fenetre
from src.taches.ressources import ressources_de
from src.taches.stockage import Stockage, TacheInconnue, chemin_par_defaut, etat_superviseur
from src.utils.logger import get_logger

logger = get_logger(__name__)

#: Ce que le crawl écrit quand un défi attend un humain (`crawl4ai_scraper_base`).
MARQUE_DE_DEFI = "fenêtre au premier plan, résous-le"

#: Combien de tâches finies la liste garde à l'écran.
FINIES_MONTREES = 40


@dataclass(frozen=True)
class Rattrapage:
    """Ce que la GUI trouve au lancement (bandeau) : la file restée en attente
    et les tâches qu'un superviseur mort a laissées « en cours »."""

    en_attente: int
    interrompues: tuple[Tache, ...]
    #: Titres des planifications échues app fermée, non automatiques.
    planifiees: tuple[str, ...] = ()

    @property
    def vide(self) -> bool:
        return not self.en_attente and not self.interrompues and not self.planifiees


def _peut_partir(t: Tache, maintenant: datetime) -> bool:
    """L'heure le permet (`pas_avant`, fenêtre) ; le reste est affaire de rang."""
    a_l_heure = t.pas_avant is None or t.pas_avant <= maintenant
    return a_l_heure and dans_la_fenetre(t.fenetre, maintenant)


def ordre_d_affichage(taches: list[Tache], maintenant: datetime) -> dict[str, list[Tache]]:
    """PUR. Les sections du centre : en cours, en attente (ordre de la file),
    planifiées (pas avant une heure future), finies (plus récentes d'abord)."""
    actives = [t for t in taches if t.etat in ACTIFS]
    attente = sorted((t for t in taches if t.etat is Etat.EN_ATTENTE), key=ordre_de_file)
    planifiees = [t for t in attente if not _peut_partir(t, maintenant)]
    attente = [t for t in attente if t not in planifiees]
    finies = sorted(
        (t for t in taches if t.finie),
        key=lambda t: (t.fin or t.cree_le or datetime.min),
        reverse=True,
    )[:FINIES_MONTREES]
    return {"actives": actives, "attente": attente, "planifiees": planifiees, "finies": finies}


def args_des_echecs(args: tuple[str, ...]) -> tuple[str, ...] | None:
    """PUR. `credits X …` → `credits X --echecs` ; None pour une étape sans suivi
    d'échecs par morceau."""
    if len(args) < 2 or args[0] not in ("credits", "enrich", "cycle"):
        return None
    marque = () if args[0] == "cycle" else (gardes.MARQUE_ARTISTE_ENTIER,)
    return (args[0], args[1], "--echecs", *marque)


def avant_pour(attente: list[Tache], tache_id: int, sens: str) -> tuple[bool, int | None]:
    """PUR. Pour `Stockage.deplacer` : (bouger ?, ID devant lequel la poser ;
    None = en fin). `sens` : « tete », « haut », « bas », « fin »."""
    ids = [t.id for t in attente]
    if tache_id not in ids:
        return False, None
    i = ids.index(tache_id)
    if sens == "tete":
        return i > 0, ids[0]
    if sens == "haut":
        return i > 0, ids[i - 1] if i > 0 else None
    if sens == "bas":
        if i >= len(ids) - 1:
            return False, None
        return True, ids[i + 2] if i + 2 < len(ids) else None
    if sens == "fin":
        return i < len(ids) - 1, None
    raise ValueError(f"sens inconnu : {sens!r}")


class FileTaches(QObject):
    """`changee()` : la file relue ; `terminee(tache)` : une tâche vue en cours
    vient de finir ; `etape(tache)` : une tâche en cours change d'étape."""

    changee = pyqtSignal()
    terminee = pyqtSignal(object)
    etape = pyqtSignal(object)
    #: Un run en cours vient de mettre un défi Cloudflare au premier plan.
    attend_humain = pyqtSignal(object)

    def __init__(
        self,
        stockage: Stockage,
        hote=None,
        *,
        externe: str | None = None,
        rattrapage: Rattrapage | None = None,
        intervalle_ms: int = 1000,
        horloge: Callable[[], datetime] = datetime.now,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.stockage = stockage
        #: `taches.hote.Hote` quand la GUI héberge le superviseur, sinon None.
        self.hote = hote
        #: Pourquoi la GUI n'héberge pas (un autre superviseur tient la file).
        self.externe = externe
        self.rattrapage = rattrapage or Rattrapage(0, ())
        self.horloge = horloge
        self.taches: list[Tache] = []
        self._historique: list[Execution] | None = None  # relu après chaque run
        self._prevues: dict[int, float | None] = {}
        #: Mises en pause : leur commande revient en tête quand le run s'est arrêté.
        self._en_pause: set[int] = set()
        self._lus: dict[int, int] = {}  # journal des runs en cours : octets déjà lus
        self._passages: tuple[object, list[estimation.Passage]] = (None, [])
        self._suivies: dict[int, str | None] = {}  # id → étape (None : en attente)
        self._minuterie = QTimer(self)
        self._minuterie.timeout.connect(self.relire)
        self.relire()
        self._minuterie.start(intervalle_ms)

    # ── ouverture : héberger, sinon être client ──
    @classmethod
    def ouvrir(cls, chemin: Path | None = None, racine: Path | None = None, parent=None):
        """La file de l'app : `data/taches.db`, superviseur hébergé si personne
        ne le tient. File restée en attente ou tâches interrompues = RETENUE
        jusqu'à ce que l'utilisateur dise « Lancer » (bandeau de rattrapage)."""
        from src.taches.hote import Hote
        from src.taches.superviseur import (
            SAUVEGARDE_RECENTE_S,
            Reglages,
            Superviseur,
            SuperviseurDejaLance,
        )

        stockage = Stockage(chemin or chemin_par_defaut())
        if racine is None:
            from src.config import BASE_DIR

            racine = Path(BASE_DIR)
        maintenant = datetime.now()
        # Planifiée plus tard, elle n'est pas à rattraper et ne retient pas la file.
        en_attente = sum(_peut_partir(t, maintenant) for t in stockage.lister([Etat.EN_ATTENTE]))
        orphelines = stockage.lister(ACTIFS)
        echues = tuple(p.titre for p in a_confirmer(stockage.planifications(), maintenant))
        reglages = Reglages(
            racine=racine,
            planifier=True,
            budget_genius=True,
            sauvegarde_recente_s=SAUVEGARDE_RECENTE_S,
        )
        hote = Hote(Superviseur(stockage, reglages))
        try:
            interrompues = hote.demarrer(retenue=bool(en_attente or orphelines or echues))
        except SuperviseurDejaLance:
            etat = etat_superviseur(stockage)
            pid = f" (PID {etat.pid})" if etat and etat.pid else ""
            externe = f"Un autre superviseur sert la file{pid} : l'app n'est que cliente."
            logger.info(externe)
            return cls(stockage, None, externe=externe, parent=parent)
        rattrapage = Rattrapage(en_attente, tuple(interrompues), echues)
        if rattrapage.vide:
            hote.retenir(False)
        return cls(stockage, hote, rattrapage=rattrapage, parent=parent)

    # ── lecture ──
    @property
    def heberge(self) -> bool:
        return self.hote is not None

    @property
    def retenue(self) -> bool:
        return self.hote is not None and self.hote.sup.retenue

    @property
    def message_superviseur(self) -> str:
        if self.hote is None:
            return self.externe or ""
        sup = self.hote.sup
        return sup.refus or sup.message or ""

    def sections(self) -> dict[str, list[Tache]]:
        return ordre_d_affichage(self.taches, self.horloge())

    def duree_prevue(self, t: Tache) -> float | None:
        """La durée que l'historique annonce, pour une tâche qui n'est pas finie."""
        if t.finie:
            return None
        if self._historique is None:
            self._historique = self.stockage.executions()
        if t.id not in self._prevues:
            self._prevues[t.id] = estimation.duree_prevue(t, self._historique)
        return self._prevues[t.id]

    def actives(self) -> list[Tache]:
        return [t for t in self.taches if t.etat in ACTIFS]

    def tache(self, tache_id: int | None) -> Tache | None:
        return next((t for t in self.taches if t.id == tache_id), None)

    def relire(self) -> None:
        try:
            self.taches = self.stockage.lister()
        except (SQLAlchemyError, OSError) as e:  # la minuterie ne doit pas mourir
            logger.warning(f"File des tâches illisible : {e}")
            return
        # Suivies dès l'attente : une tâche courte qui part et finit entre deux
        # lectures dit quand même sa fin ; une annulation n'est pas une fin.
        vues = self._suivies
        for t in self.taches:
            if not t.finie:
                if t.etat in ACTIFS and vues.get(t.id) not in (None, t.etape):
                    self.etape.emit(t)
                vues[t.id] = t.etape if t.etat in ACTIFS else None
            elif t.id in vues:
                del vues[t.id]
                self._historique = None
                self._prevues.clear()
                if t.id in self._en_pause:
                    self._en_pause.discard(t.id)
                    # En hausse : le run est allé au bout, l'audit seul monte (R8).
                    if t.etat not in (Etat.OK, Etat.EN_HAUSSE):
                        self._remettre_en_tete(t)
                        continue  # en pause, pas finie
                if t.etat is not Etat.ANNULEE:
                    self.terminee.emit(t)
        self._guetter_les_defis()
        self.changee.emit()

    def _guetter_les_defis(self) -> None:
        for t in self.actives():
            if not t.journal:
                continue
            debut = self._lus.get(t.id, 0)
            try:
                with open(t.journal, "rb") as f:
                    f.seek(debut)
                    neuf = f.read()
            except OSError:
                continue
            complet = neuf.rfind(b"\n") + 1  # la dernière ligne s'écrit peut-être encore
            self._lus[t.id] = debut + complet
            if MARQUE_DE_DEFI in neuf[:complet].decode("utf-8", errors="replace"):
                self.attend_humain.emit(t)

    # ── prévisions ──
    def passages(self) -> list[estimation.Passage]:
        """La file déroulée (`estimation.simuler`), refaite quand elle change, sinon
        toutes les 30 s."""
        maintenant = self.horloge()
        cle = (
            tuple((t.id, t.etat, t.rang, t.args) for t in self.taches if not t.finie),
            maintenant.timestamp() // 30,
        )
        if self._passages[0] != cle:
            vivantes = [t for t in self.taches if not t.finie or self._sert_a_une_autre(t)]
            self._passages = (cle, estimation.simuler(vivantes, self.duree_prevue, maintenant))
        return self._passages[1]

    def _sert_a_une_autre(self, t: Tache) -> bool:
        return any(t.id in x.depend_de for x in self.taches if x.etat is Etat.EN_ATTENTE)

    def annonce_de_fin(self) -> str | None:
        """« Fin vers 6 h 40 » pour ce qui tourne et ce qui attend (pas les planifiées)."""
        maintenant = self.horloge()
        siennes = {t.id for t in self.actives() + self.sections()["attente"]}
        passages = [p for p in self.passages() if p.tache.id in siennes]
        if not passages:
            return None
        fin = max(p.fin for p in passages)
        inconnues = sum(self.duree_prevue(p.tache) is None for p in passages)
        jour = "" if fin.date() == maintenant.date() else f"le {fin:%d/%m} "
        n = len(passages)
        texte = f"{n} tâche{'s' if n > 1 else ''}"
        if inconnues == n:
            return f"{texte}, durée inconnue"
        if inconnues:
            s = "s" if inconnues > 1 else ""
            return (
                f"{texte}, fin {jour}pas avant {fin:%H:%M} " f"({inconnues} durée{s} inconnue{s})"
            )
        return f"{texte}, fin {jour}vers {fin:%H:%M}"

    # ── actions ──
    def mettre_en_file(self, args: tuple[str, ...], titre: str) -> Tache | None:
        """None si refusée ou déjà en attente (la raison est journalisée)."""
        raisons: list[str] = []
        tache = client.mettre_en_file(
            self.stockage, list(args), titre=titre, origine=Origine.MANUELLE, ecrire=raisons.append
        )
        if tache is None:
            logger.info(" ; ".join(raisons))
        self._apres_action()
        return tache

    def genantes(self, args: tuple[str, ...]) -> int:
        """Combien de tâches, en cours ou devant elle, tiennent ce qu'il lui faut :
        zéro, elle part tout de suite, à côté des autres."""
        tenues = ressources_de(args)
        return sum(bool(tenues & t.ressources) for t in self.actives() + self.sections()["attente"])

    def deja_en_file(self, args: tuple[str, ...]) -> bool:
        return any(t.etat is Etat.EN_ATTENTE and t.args == tuple(args) for t in self.taches)

    def annuler(self, tache_id: int) -> None:
        t = self.stockage.tache(tache_id)
        if t.etat is Etat.EN_ATTENTE:
            self.stockage.changer_etat(tache_id, Etat.ANNULEE)
        self._apres_action()

    def arreter(self, tache_id: int) -> None:
        """Arrêt propre, entre deux morceaux : le run le lit dans la file."""
        t = self.stockage.tache(tache_id)
        if t.etat is Etat.EN_COURS:
            self.stockage.changer_etat(tache_id, Etat.ARRET_DEMANDE)
        self._apres_action()

    def mettre_en_pause(self, tache_id: int) -> None:
        """Arrêt propre, file retenue, et la même commande remise en tête : sans
        forcer, elle reprend où elle en était (ce qui manque encore). Jamais de
        suspension du processus : il tiendrait la base et le navigateur."""
        if self.hote is None or self.stockage.tache(tache_id).etat is not Etat.EN_COURS:
            return
        self._en_pause.add(tache_id)
        self.retenir(True)
        self.arreter(tache_id)

    def _remettre_en_tete(self, t: Tache) -> None:
        nouvelle = client.mettre_en_file(
            self.stockage,
            list(t.args),
            titre=t.titre,
            fenetre=t.fenetre,
            origine=t.origine,
            ecrire=logger.info,
        )
        tete = min(self.stockage.lister([Etat.EN_ATTENTE]), key=ordre_de_file)
        if nouvelle is not None and tete.id != nouvelle.id:
            self.stockage.deplacer(nouvelle.id, tete.id)
        self.taches = self.stockage.lister()

    def deplacer(self, tache_id: int, sens: str) -> None:
        bouger, avant = avant_pour(self.sections()["attente"], tache_id, sens)
        if bouger:
            try:
                self.stockage.deplacer(tache_id, avant)
            except TacheInconnue as e:
                logger.info(f"Déplacement impossible : {e}")
        self._apres_action()

    def remettre(self, tache_id: int, *, en_tete: bool = False) -> Tache | None:
        """Une tâche finie (interrompue, en erreur…) remise en file, à l'identique."""
        t = self.stockage.tache(tache_id)
        nouvelle = self.mettre_en_file(t.args, t.titre)
        if nouvelle is not None and en_tete:
            self.deplacer(nouvelle.id, "tete")
        return nouvelle

    def dupliquer(self, tache_id: int) -> Tache | None:
        """La même demande, encore une fois, après celle qui tourne ou qui a fini."""
        return self.remettre(tache_id)

    def relancer_ses_echecs(self, tache_id: int) -> Tache | None:
        """Les seuls morceaux en échec, pour les étapes qui savent les choisir."""
        args = args_des_echecs(self.stockage.tache(tache_id).args)
        if args is None:
            return None
        return self.mettre_en_file(args, f"Échecs {args[0]} — {args[1]}")

    @property
    def arret_apres(self) -> int | None:
        return self.hote.sup.arret_apres if self.hote is not None else None

    def arreter_apres(self, tache_id: int | None) -> None:
        """La file s'arrête une fois cette tâche finie ; None l'annule."""
        if self.hote is not None:

            def poser(sup) -> None:
                sup.arret_apres = tache_id

            self.hote.demander(poser)
            self.hote.sup.arret_apres = tache_id  # lu tout de suite par l'IHM
        self._apres_action()

    def lancer_le_rattrapage(self) -> None:
        """« Lancer » du bandeau : les interrompues remises en tête, file relâchée."""
        for t in reversed(self.rattrapage.interrompues):
            if t.args[:1] != ("fin-de-run",):
                self.remettre(t.id, en_tete=True)
        self.rattrapage = Rattrapage(0, ())
        self.retenir(False)

    def retenir(self, oui: bool) -> None:
        if self.hote is not None:
            self.hote.retenir(oui)
            self.hote.sup.retenue = oui  # lu tout de suite par l'IHM ; la boucle le repose
        self._apres_action()

    def reessayer(self) -> None:
        if self.hote is not None:
            self.hote.reessayer()
        self._apres_action()

    def _apres_action(self) -> None:
        if self.hote is not None:
            self.hote.reveiller()
        self.relire()

    def fermer_minuterie(self) -> None:
        self._minuterie.stop()
