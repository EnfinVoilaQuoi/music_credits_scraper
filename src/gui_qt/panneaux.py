"""Les fenêtres ouvertes depuis la barre du haut, chacune avec la pastille qui dit
qu'elle attend quelqu'un : formations, décisions, certifications, santé ; et les
nouveautés de l'artiste, portées par le bouton Discographie.

Une pastille se compte en fond : sa réponse ne se pose que si l'artiste est encore
celui de l'écran (`Chargeur.est_charge`).
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6 import sip
from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtWidgets import QMessageBox, QWidget

from src.gui_qt.barre_artiste import BarreArtiste
from src.gui_qt.barre_flux import BarreFlux
from src.gui_qt.centre_taches import fin_du_journal
from src.gui_qt.chargeur import Chargeur
from src.gui_qt.file_taches import FileTaches
from src.gui_qt.formations import FenetreFormations
from src.gui_qt.pont import Taches, en_fond
from src.presentation import formations as presentation_formations
from src.utils.logger import get_logger

logger = get_logger(__name__)


class Panneaux(QObject):
    #: L'ID d'une fiche à montrer, demandée par le panneau Décisions.
    fiche_demandee = pyqtSignal(int)

    def __init__(
        self,
        runtime,
        chargeur: Chargeur,
        barre: BarreArtiste,
        flux: BarreFlux,
        taches: Taches,
        file: FileTaches,
        mettre_en_file: Callable[..., bool],
        fenetre: QWidget,
    ) -> None:
        super().__init__(fenetre)
        self.runtime = runtime
        self.chargeur = chargeur
        self.barre = barre
        self.flux = flux
        self.taches = taches
        self.file = file
        self.mettre_en_file = mettre_en_file
        self.fenetre = fenetre
        self.verification = None  # nouveautés de l'artiste chargé
        barre.b_formations.clicked.connect(lambda _: self.ouvrir_formations())
        barre.b_decisions.clicked.connect(lambda _: self.ouvrir_decisions())
        barre.b_certifs.clicked.connect(lambda _: self.ouvrir_certifs())
        barre.b_sante.clicked.connect(lambda _: self.ouvrir_sante())
        flux.nouveautes_demandees.connect(self.montrer_nouveautes)

    def activer(self, charge: bool) -> None:
        """Ces deux fenêtres portent sur l'artiste chargé."""
        self.barre.b_formations.setEnabled(charge)
        self.barre.b_decisions.setEnabled(charge)

    # ── formations ───────────────────────────────────────────────────────────
    def compter_formations(self) -> None:
        c = self.chargeur.chargement
        if c is None:
            self.barre.b_formations.poser_pastille(None)
            return
        artist_id = c.artist.id

        def compter():
            from src.utils.formations import candidats_de_base

            relations = self.runtime.data_manager.get_artist_relations(artist_id, status=None)
            return presentation_formations.a_decider(candidats_de_base(relations))

        def poser(n) -> None:
            if self.chargeur.est_charge(artist_id):
                self.barre.b_formations.poser_pastille("!" if n else None)

        en_fond(compter, poser, lambda m: logger.debug(f"Formations non comptées : {m}"))

    def ouvrir_formations(self) -> None:
        c = self.chargeur.chargement
        if c is None:
            return
        d = FenetreFormations(self.runtime, c.artist, self.fenetre)
        nom = c.artist.name
        d.modifie.connect(lambda: self.chargeur.recharger(nom))
        self.barre.b_formations.setObjectName("actif")
        self.barre.b_formations.style().polish(self.barre.b_formations)
        d.exec()
        self.barre.b_formations.setObjectName("")
        self.barre.b_formations.style().polish(self.barre.b_formations)

    # ── décisions • erreurs ──────────────────────────────────────────────────
    def compter_decisions(self) -> None:
        """La pastille « ! » : des décisions attendent (analyse hors ligne, en fond)."""
        c = self.chargeur.chargement
        if c is None:
            self.barre.b_decisions.poser_pastille(None)
            return
        artist = c.artist

        def compter() -> int:
            from src.presentation.decisions import a_trancher
            from src.services.revue import analyser

            return a_trancher(analyser(self.runtime.data_manager, artist))

        def poser(n) -> None:
            if self.chargeur.est_charge(artist.id):
                self.barre.b_decisions.poser_pastille("!" if n else None)

        en_fond(compter, poser, lambda m: logger.debug(f"Décisions non comptées : {m}"))

    def _renvois_decisions(self) -> dict:
        """Les fenêtres vers lesquelles une action du panneau renvoie."""

        def pas_encore(quoi: str):
            def renvoi(*_):
                QMessageBox.information(
                    self.fenetre,
                    "Décisions",
                    f"{quoi} n'a pas encore sa fenêtre en Qt : passez par la version "
                    "CustomTkinter (`python src/main.py`).",
                )

            return renvoi

        def lire_piste_deezer(tid):
            # Appelé depuis le fil de fond de l'action (réseau) : le pont vers la
            # boucle asyncio, comme la fenêtre CustomTkinter.
            from src.concurrency import async_loop

            enricher = self.runtime.data_enricher
            return async_loop.run_sync(enricher.deezer_client.get_track_async(enricher.http, tid))

        return {
            "fusion": pas_encore("La fusion de deux fiches"),
            "groupes": lambda: QTimer.singleShot(0, self.ouvrir_formations),
            "ecarts_deezer": pas_encore("Les écarts Deezer"),
            "lire_piste_deezer": lire_piste_deezer,
        }

    def ouvrir_decisions(self) -> None:
        from src.gui_qt.decisions import FenetreDecisions

        c = self.chargeur.chargement
        if c is None:
            return
        nom = c.artist.name
        d = FenetreDecisions(self.runtime, c.artist, self._renvois_decisions(), self.fenetre)
        from src.presentation.decisions import a_trancher

        self.barre.b_decisions.poser_pastille("!" if a_trancher(d.revue) else None)
        d.compte.connect(lambda n: self.barre.b_decisions.poser_pastille("!" if n else None))
        d.modifie.connect(lambda: self.chargeur.recharger(nom))
        d.ouvrir_fiche.connect(self.fiche_demandee)
        d.show()

    # ── certifications ───────────────────────────────────────────────────────
    def compter_certifs(self) -> None:
        """La pastille « ! » : une base de certifs attend sa mise à jour (lu en fond)."""
        from src.gui_qt.certifs import _etats_reels
        from src.presentation.certifs import a_mettre_a_jour

        def compter() -> int:
            return sum(a_mettre_a_jour(frais) for _, frais in _etats_reels())

        en_fond(
            compter,
            lambda n: self.barre.b_certifs.poser_pastille("!" if n else None),
            lambda m: logger.debug(f"Bases de certifs non lues : {m}"),
        )

    def ouvrir_certifs(self) -> None:
        from src.gui_qt.certifs import FenetreCertifs

        c = self.chargeur.chargement
        artist = c.artist if c is not None else None
        d = FenetreCertifs(
            self.runtime,
            self.taches,
            artist,
            mettre_en_file=self.mettre_en_file,
            parent=self.fenetre,
            debug=self.barre.debug,
        )
        d.a_jour.connect(lambda n: self.barre.b_certifs.poser_pastille("!" if n else None))

        def apres(tache) -> None:
            # Une MàJ de certifs mise en file vient de finir : l'état se relit.
            if tache.args[:1] == ("certifs",) and not sip.isdeleted(d):
                d.relire()
                if tache.args[1:2] in (("noms",), ("nettoyer",), ("combler",)):
                    d.montrer_rapport(tache.titre, fin_du_journal(tache.journal))

        self.file.terminee.connect(apres)
        file = self.file

        def oublier() -> None:
            # À la fermeture de l'app, la file peut être détruite avant cette fenêtre :
            # une exception ici tuait l'app (2026-12-22).
            if not sip.isdeleted(file):
                file.terminee.disconnect(apres)

        d.destroyed.connect(oublier)
        d.show()

    # ── santé des sources ────────────────────────────────────────────────────
    def ouvrir_sante(self) -> None:
        from src.gui_qt.sante import FenetreSante
        from src.observability.repository import SourceUsageRepository
        from src.utils.source_health import SOURCES, check_all, load_health, save_health

        def sonder(niveau: str) -> dict:
            save_health(check_all(level=niveau))
            return load_health()

        engine = self.runtime.data_manager.engine
        d = FenetreSante(SourceUsageRepository(engine), SOURCES, load_health, sonder, self.fenetre)
        d.sondee.connect(lambda n: self.barre.b_sante.poser_pastille("!" if n else None))
        d.show()

    # ── nouveautés (pastille de Discographie) ────────────────────────────────
    def verifier_nouveautes(self, *, force: bool = False) -> None:
        """Les titres Genius absents de la base (`services.nouveautes`, cache
        d'un jour). La pastille de Discographie en porte le nombre."""
        c = self.chargeur.chargement
        self.verification = None
        self.flux.noter_nouveautes(0)
        if c is None:
            return
        artist = c.artist

        def travail():
            from src.services import nouveautes

            return nouveautes.verifier(self.runtime, artist, force=force)

        en_fond(
            travail,
            lambda v: self._sur_nouveautes(artist, v),
            lambda message: logger.debug(f"Nouveautés non vérifiées : {message}"),
            nom="qt:nouveautes",
        )

    def _sur_nouveautes(self, artist, verification) -> None:
        # La vérification en fond peut revenir après la fermeture de la fenêtre.
        if sip.isdeleted(self.flux):
            return
        if not self.chargeur.est_charge(artist.id):
            return
        self.verification = verification
        self.flux.noter_nouveautes(len(verification.nouveautes))

    def montrer_nouveautes(self) -> None:
        from src.services import nouveautes

        v = self.verification
        if v is None or self.chargeur.nom is None:
            return
        QMessageBox.information(
            self.fenetre, "Nouveaux titres", nouveautes.resume(v, self.chargeur.nom)
        )
