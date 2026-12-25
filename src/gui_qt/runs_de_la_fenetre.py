"""Les runs demandés depuis la fenêtre : confirmer, mettre en file, suivre, dire la
fin ; la liste de tâches et le bandeau de rattrapage.

Les runs tournent en sous-processus (`gui_qt.file_taches`) : ici, on ne fait que les
demander et montrer leur état.
"""

from __future__ import annotations

from collections.abc import Sequence

from PyQt6.QtCore import QObject, QSettings, Qt, pyqtSignal
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QWidget

from src.gui_qt.barre_artiste import INFOBULLE_FILE
from src.gui_qt.barre_flux import CYCLE, BarreFlux
from src.gui_qt.centre_taches import LIBELLES, CentreTaches
from src.gui_qt.chargeur import Chargeur
from src.gui_qt.file_taches import FileTaches
from src.gui_qt.widgets import BoutonPastille
from src.presentation import runs
from src.taches.gardes import bilans_du_run
from src.taches.modele import A_REGARDER, Origine, artiste_de


class BandeauRattrapage(QFrame):
    """Au lancement : la file restée en attente et les tâches interrompues
    (app fermée, plantage, veille) attendent un « Lancer » (décision
    utilisateur 2026-12-18) — rien ne repart seul."""

    voir = pyqtSignal()

    def __init__(self, file: FileTaches) -> None:
        super().__init__()
        self.file = file
        self.setObjectName("bandeau")
        h = QHBoxLayout(self)
        h.setContentsMargins(8, 4, 8, 4)
        r = file.rattrapage
        morceaux = []
        if r.en_attente:
            morceaux.append(f"{r.en_attente} tâche{'s' if r.en_attente > 1 else ''} en file")
        if r.planifiees:
            n = len(r.planifiees)
            morceaux.append(f"{n} planification{'s' if n > 1 else ''} échue{'s' if n > 1 else ''}")
        if r.interrompues:
            n = len(r.interrompues)
            morceaux.append(
                f"{n} interrompue{'s' if n > 1 else ''} (remise{'s' if n > 1 else ''} en tête)"
            )
        self.texte = QLabel(
            "À rattraper depuis la dernière fois : " + " · ".join(morceaux) if morceaux else ""
        )
        self.b_rattraper = QPushButton("Lancer")
        self.b_rattraper.setObjectName("accent")
        self.b_rattraper.clicked.connect(lambda _: self._lancer())
        b_voir = QPushButton("Voir")
        b_voir.clicked.connect(lambda _: self.voir.emit())
        b_plus_tard = QPushButton("Plus tard")
        b_plus_tard.setToolTip("La file reste retenue : « Reprendre la file » dans la liste.")
        b_plus_tard.clicked.connect(lambda _: self.setVisible(False))
        h.addWidget(self.texte, 1)
        for b in (self.b_rattraper, b_voir, b_plus_tard):
            h.addWidget(b)
        self.setVisible(not r.vide)

    def _lancer(self) -> None:
        self.file.lancer_le_rattrapage()
        self.setVisible(False)


class RunsDeLaFenetre(QObject):
    #: Un run de l'artiste chargé a pu ajouter des titres (discographie, Run Complet).
    discographie_finie = pyqtSignal()

    def __init__(
        self,
        file: FileTaches,
        chargeur: Chargeur,
        flux: BarreFlux,
        b_file: BoutonPastille,
        reglages: QSettings,
        fenetre: QWidget,
    ) -> None:
        super().__init__(fenetre)
        self.file = file
        self.chargeur = chargeur
        self.flux = flux
        self.b_file = b_file
        self.reglages = reglages
        self.fenetre = fenetre
        self.centre: CentreTaches | None = None
        self.bandeau = BandeauRattrapage(file)
        self.bandeau.voir.connect(self.ouvrir_centre)
        b_file.clicked.connect(lambda _: self.ouvrir_centre())
        flux.flux_demande.connect(self.demander_flux)
        flux.cycle_demande.connect(self.demander_cycle)
        file.changee.connect(self.suivre)
        file.terminee.connect(self.sur_fin)
        file.etape.connect(self._sur_etape)

    # ── demander ─────────────────────────────────────────────────────────────
    def _confirmer(self, titre: str, texte: str) -> bool:
        """Jamais en silence : chaque run dit sa portée avant de partir."""
        r = QMessageBox.question(self.fenetre, titre, texte)
        return r == QMessageBox.StandardButton.Yes

    def demander_flux(self, cle: str, libelle: str) -> None:
        if self.flux.boutons[cle].en_cours:
            self.ouvrir_centre()
            return
        c = self.chargeur.chargement
        if c is None:
            return
        quoi = f"« {libelle} » sur {c.artist.name}"
        if cle == "disco":
            args = runs.args_disco(self.flux.options_disco, c.artist.name)
            self._demander(libelle, args, quoi, runs.resume_disco(self.flux.options_disco))
            return
        portee = self.flux.portees[cle]
        try:
            args = runs.args_flux(cle, portee, self.flux.coches(), c.artist.name)
        except runs.RunImpossible as e:
            QMessageBox.information(self.fenetre, libelle, str(e))
            return
        resume = runs.resume_portee(cle, portee, len(self.flux.coches()))
        self._demander(libelle, args, quoi, resume)

    def demander_cycle(self) -> None:
        cle, libelle, _ = CYCLE
        if self.flux.boutons[cle].en_cours:
            self.ouvrir_centre()
            return
        c = self.chargeur.chargement
        if c is None:
            return
        try:
            args = runs.args_complet(self.flux.mode_complet, c.artist.name)
        except runs.RunImpossible as e:
            QMessageBox.information(self.fenetre, libelle, str(e))
            return
        mode = runs.LIBELLES_COMPLET[self.flux.mode_complet]
        self._demander(
            libelle,
            args,
            f"toutes les étapes sur {c.artist.name}",
            "Discographie, identité, crédits, données tech., streams, certifications — "
            f"{mode.lower()}",
        )

    def _demander(self, libelle: str, args: tuple[str, ...], quoi: str, portee: str) -> None:
        """Met le run en FILE — toujours après une confirmation qui dit sa
        portée et quand il partira."""
        self.mettre_en_file(args, f"{libelle} — {self.chargeur.nom}", quoi, portee)

    def mettre_en_file(
        self,
        args: tuple[str, ...],
        titre: str,
        quoi: str | None = None,
        portee: str = "",
        suite: Sequence[tuple[tuple[str, ...], str]] = (),
    ) -> bool:
        """Pour les boutons et les autres fenêtres (certifs) : confirmation,
        puis mise en file. `suite` : d'autres (commande, titre) de la même demande,
        sous la même confirmation. Vrai si la tâche est en file."""
        quoi = quoi or f"« {titre} »"
        demandes = [d for d in ((args, titre), *suite) if not self.file.deja_en_file(d[0])]
        if not demandes:
            QMessageBox.information(
                self.fenetre, titre, f"{quoi} est déjà en file (liste de tâches)."
            )
            return False
        detail = f"\n\n{portee}." if portee else ""
        avant = min(self.file.genantes(a) for a, _ in demandes)
        if avant:
            texte = (
                f"Mettre en file {quoi} ?{detail}\n\n"
                f"Il partira après {avant} tâche{'s' if avant > 1 else ''} (liste de tâches)."
            )
        else:
            texte = f"Lancer {quoi} ?{detail}"
        if self.file.retenue:
            texte += "\n\nLa file est retenue : il attendra « Reprendre la file »."
        if not self.file.heberge:
            texte += f"\n\n{self.file.externe or 'Aucun superviseur : il attendra.'}"
        if not self._confirmer(titre, texte):
            return False
        if not [t for a, dit in demandes if (t := self.file.mettre_en_file(a, dit)) is not None]:
            QMessageBox.warning(
                self.fenetre, titre, f"{quoi} n'a pas été mis en file (voir le journal)."
            )
            return False
        return True

    # ── suivre ───────────────────────────────────────────────────────────────
    def _cle_du_bouton(self, tache) -> str | None:
        """Le bouton de flux d'une tâche de l'artiste CHARGÉ (sinon None)."""
        if not self._de_l_artiste_charge(tache):
            return None
        if tache.args[:1] == ("cycle",):
            return "cycle"
        for cle, commande in runs.COMMANDES.items():
            if tuple(tache.args[: len(commande)]) == commande and cle in self.flux.boutons:
                return cle
        return None

    def _de_l_artiste_charge(self, tache) -> bool:
        return self.chargeur.nom is not None and artiste_de(tache) == self.chargeur.nom

    def suivre(self) -> None:
        """La file a bougé : boutons, pastille de la liste, bandeau."""
        en_cours: dict[str, object] = {}
        for t in self.file.actives():
            cle = self._cle_du_bouton(t)
            if cle is not None:
                en_cours.setdefault(cle, t)
        self.flux.montrer_les_runs(en_cours)
        self.flux.activer(self.chargeur.chargement is not None)
        n = len(self.file.actives()) + len(self.file.sections()["attente"])
        self.b_file.poser_pastille(("⏸" if self.file.retenue else "") + str(n) if n else None)
        self.b_file.setToolTip(self.file.annonce_de_fin() or INFOBULLE_FILE)
        self.bandeau.setVisible(not self.file.rattrapage.vide)

    def _sur_etape(self, tache) -> None:
        # Une étape finie a écrit ses fiches : la table les montre pendant le run.
        if self._de_l_artiste_charge(tache):
            self.chargeur.relire()

    def sur_fin(self, tache) -> None:
        if tache.args[:1] == ("fin-de-run",):
            return
        if tache.args[:2] == ("certifs", "noms") and tache.etat not in A_REGARDER:
            return  # son rapport s'ouvre dans la fenêtre Certifications
        if self._de_l_artiste_charge(tache):
            self.chargeur.relire()
            if tache.args[:1] in (("disco",), ("cycle",)):
                self.discographie_finie.emit()
        if tache.origine is Origine.REGLE and tache.etat not in A_REGARDER:
            return  # lancée par une règle : la liste de tâches suffit
        etat = LIBELLES.get(tache.etat, tache.etat.value)
        icone = (
            QMessageBox.Icon.Warning if tache.etat in A_REGARDER else QMessageBox.Icon.Information
        )
        texte = f"{' '.join(tache.args)}\n\nCode de sortie : {tache.code}"
        if tache.journal:
            texte += f"\nJournal : {tache.journal}"
        boite = QMessageBox(icone, f"{tache.titre} — {etat}", texte, parent=self.fenetre)
        boite.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        if bilans := bilans_du_run(tache.journal):
            boite.setDetailedText(bilans)
        boite.show()

    def ouvrir_centre(self) -> None:
        if self.centre is None:
            self.centre = CentreTaches(self.file, self.fenetre, self.reglages)
            self.centre.ouvrir_artiste.connect(self.chargeur.charger)
        self.centre.show()
        self.centre.raise_()
