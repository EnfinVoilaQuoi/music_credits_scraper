"""L'HÔTE du superviseur dans une application (GUI Qt) : la même boucle que
`taches servir`, sur un fil de fond, pilotée par des DEMANDES.

Le fil de l'interface ne touche jamais le superviseur directement (ses runs
suivis changent pendant un tour) : il dépose une demande — fermer, retenir la
file, retenter après un refus — que la boucle applique au début du tour
suivant, réveillée tout de suite.

Un seul superviseur par `taches.db` (`Verrou`) : si un `taches servir` ou un
`lot_runs` le tient déjà, l'application n'est qu'un CLIENT de sa file
(`demarrer` lève `SuperviseurDejaLance`).
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable

from src.taches.modele import Tache
from src.taches.superviseur import Fermeture, Superviseur, Verrou

logger = logging.getLogger(__name__)


def _fil_enregistre(corps: Callable[[], None], nom: str) -> None:
    from src.concurrency import lifecycle

    lifecycle.start_worker(corps, name=nom)


class Hote:
    def __init__(
        self,
        superviseur: Superviseur,
        *,
        lancer_fil: Callable[[Callable[[], None], str], None] = _fil_enregistre,
    ) -> None:
        self.sup = superviseur
        self._lancer_fil = lancer_fil
        self._verrou = Verrou(superviseur.stockage.chemin)
        self._demandes: queue.SimpleQueue[Callable[[Superviseur], None]] = queue.SimpleQueue()
        self._reveil = threading.Event()
        self._on_ferme = threading.Event()
        superviseur.interrompre = self._on_ferme.is_set
        #: Posé quand la boucle est sortie (fermeture aboutie ou erreur).
        self.fini = threading.Event()
        self.erreur: BaseException | None = None
        self.interrompues: list[Tache] = []

    # ── démarrage ──
    def demarrer(self, *, retenue: bool = False) -> list[Tache]:
        """Prend le verrou (lève `SuperviseurDejaLance` sinon), dit INTERROMPUES
        les tâches d'un superviseur mort, puis lance la boucle. `retenue` : rien
        ne part avant `retenir(False)` (rattrapage à confirmer). Rend les tâches
        interrompues."""
        self._verrou.prendre()
        try:
            self.sup.retenue = retenue
            self.interrompues = self.sup.demarrer()
        except BaseException:
            self._verrou.rendre()
            raise
        self._lancer_fil(self._boucle, "taches:superviseur")
        return self.interrompues

    # ── demandes (fil de l'interface) ──
    def demander(self, action: Callable[[Superviseur], None]) -> None:
        self._demandes.put(action)
        self._reveil.set()

    def reveiller(self) -> None:
        """Une tâche vient d'être mise en file : la regarder sans attendre."""
        self._reveil.set()

    def fermer(self, mode: Fermeture) -> None:
        self._on_ferme.set()  # lu pendant un contrôle, avant que la boucle ne tourne
        self.demander(lambda sup: sup.fermer(mode))

    def retenir(self, oui: bool) -> None:
        def poser(sup: Superviseur) -> None:
            sup.retenue = oui

        self.demander(poser)

    def reessayer(self) -> None:
        self.demander(lambda sup: sup.reessayer())

    # ── la boucle (fil de fond) ──
    def _appliquer_les_demandes(self) -> None:
        while True:
            try:
                action = self._demandes.get_nowait()
            except queue.Empty:
                return
            action(self.sup)

    def _boucle(self) -> None:
        sup = self.sup
        try:
            while True:
                self._appliquer_les_demandes()
                sup.tour()
                if sup.fermeture is not None and sup.inactif and sup.session is None:
                    break
                self._reveil.wait(sup.r.intervalle_s)
                self._reveil.clear()
        except BaseException as exc:  # dernier ressort : runs tués, code figé retiré
            self.erreur = exc
            logger.exception("Superviseur hébergé : sortie sur erreur")
            sup._abandonner()
        finally:
            sup._veille(False)
            self._verrou.rendre()
            self.fini.set()
