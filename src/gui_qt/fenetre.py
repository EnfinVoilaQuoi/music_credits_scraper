"""La fenêtre principale PyQt6 (V1) : elle ASSEMBLE et affiche l'artiste chargé
(cartouche, table, vue Album, pied, fiche dans un panneau latéral qui suit la sélection).

Le reste vit dans des composants, chacun avec son état :
`chargeur` (l'artiste chargé), `barre_artiste`, `barre_flux` et `menu_filtre`,
`runs_de_la_fenetre` (demander et suivre un run), `panneaux` (les fenêtres et leurs
pastilles), `fermeture`. Ils se parlent par signaux ; seul celui qui porte un état
l'écrit.

Ce qui n'a pas encore sa fenêtre d'options met en FILE l'étape correspondante
(`src.cli`, mêmes défauts et même fin de run que la CLI) après une confirmation qui dit
sa portée — jamais en silence.
"""

from __future__ import annotations

from PyQt6.QtCore import QSettings, Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QDockWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from src.gui_qt import icones
from src.gui_qt.artistes import FenetreArtistes
from src.gui_qt.barre_artiste import BarreArtiste
from src.gui_qt.barre_flux import BarreFlux
from src.gui_qt.chargeur import Chargeur
from src.gui_qt.dialogues import DialogueAjout
from src.gui_qt.ecriture import ecrire
from src.gui_qt.fenetres_windows import colorer_barre_titre
from src.gui_qt.fermeture import GardeDeFermeture
from src.gui_qt.fiche import FenetreFiche, VueFiche
from src.gui_qt.file_taches import FileTaches
from src.gui_qt.gestes import GestesDuMorceau
from src.gui_qt.modele import ModeleMorceaux, ProxyMorceaux
from src.gui_qt.notifications import Notifications
from src.gui_qt.panneaux import Panneaux
from src.gui_qt.pont import Taches, en_fond
from src.gui_qt.runs_de_la_fenetre import RunsDeLaFenetre
from src.gui_qt.theme import TOKENS
from src.gui_qt.vue_albums import VueAlbums
from src.gui_qt.vue_table import VueMorceaux, colonne_triee_par_defaut
from src.gui_qt.widgets import CartoucheArtiste, PiedTable
from src.presentation import albums as presentation_albums
from src.presentation import chargement as presentation_chargement
from src.presentation import pied as presentation_pied
from src.presentation.pied import Portee
from src.services import gestes_fiche


def _cle_de_nom(nom: str) -> str:
    """Un nom d'artiste en clé QSettings : « / » et l'antislash y sont des séparateurs
    de groupe (« AC/DC »)."""
    return nom.replace("%", "%25").replace("/", "%2F").replace("\\", "%5C")


def _nom_de_cle(cle: str) -> str:
    return cle.replace("%5C", "\\").replace("%2F", "/").replace("%25", "%")


class FenetrePrincipale(QMainWindow):
    def __init__(
        self, runtime, reglages: QSettings | None = None, file: FileTaches | None = None
    ) -> None:
        super().__init__()
        self.runtime = runtime
        # Préférences d'INTERFACE (géométrie, colonnes, dernier artiste), à part
        # des secrets et réglages métier (`config.Settings`). Injectables : les
        # tests ne doivent jamais écrire dans le registre réel.
        self.reglages = reglages or QSettings("theRAPie", "GUI PyQt6")
        #: Les traitements faits DANS l'app (recherche de certifs par noms libres).
        self.taches = Taches(self)
        #: La file des runs (`taches.db`) : ils tournent en sous-processus.
        self.file = file or FileTaches.ouvrir(parent=self)
        self._fenetres_fiche: list[FenetreFiche] = []
        self.setWindowTitle("théRAPie")
        self.resize(1500, 900)

        self.modele = ModeleMorceaux(self)
        self.proxy = ProxyMorceaux(self)
        self.proxy.setSourceModel(self.modele)
        self.vue = VueMorceaux(self.modele, self.proxy)
        self.vue_albums = VueAlbums()
        #: Les projets de l'artiste chargé (`get_projets_for_artist`), lus à la
        #: première bascule en vue Album, relus après un run.
        self.projets: list[dict] | None = None
        self.pile = QStackedWidget()
        self.pile.addWidget(self.vue)
        self.pile.addWidget(self.vue_albums)
        self.cartouche = CartoucheArtiste()
        self.pied = PiedTable()
        self.fiche = VueFiche(
            contexte_versions=self._contexte_versions, decisions=gestes_fiche.decisions_de
        )
        self.gestes = GestesDuMorceau(
            runtime, lambda: self.chargement.artist, self._sauvegarder_avant, self
        )

        self.chargeur = Chargeur(runtime, self)
        self.barre = BarreArtiste(self.reglages, self)
        self.flux = BarreFlux(self.reglages, lambda: self.modele.selection, self)
        self.runs = RunsDeLaFenetre(
            self.file, self.chargeur, self.flux, self.barre.b_file, self.reglages, self
        )
        self.panneaux = Panneaux(
            runtime,
            self.chargeur,
            self.barre,
            self.flux,
            self.taches,
            self.file,
            self.runs.mettre_en_file,
            self,
        )
        self.fermeture = GardeDeFermeture(self.file, self.taches, self)

        central = QWidget()
        couche = QVBoxLayout(central)
        couche.setContentsMargins(6, 6, 6, 0)
        couche.setSpacing(6)
        couche.addLayout(self.barre)
        couche.addWidget(self.cartouche)
        couche.addLayout(self.flux)
        couche.addWidget(self.runs.bandeau)
        couche.addWidget(self.pile, 1)
        couche.addWidget(self.pied)
        self.setCentralWidget(central)

        self.dock = QDockWidget("Fiche", self)
        self.dock.setObjectName("fiche")
        self.dock.setWidget(self.fiche)
        self.dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetFloatable
        )
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)

        self._relier()
        self._restaurer()
        self._afficher_vide()
        self.runs.suivre()  # pastille et boutons dès l'ouverture, sans attendre la relecture
        QTimer.singleShot(0, self._charger_liste_artistes)
        QTimer.singleShot(0, self.panneaux.compter_certifs)
        self.notifications = Notifications(
            self.file,
            icones.icone("list-check", TOKENS["texte"]),
            self.runs.ouvrir_centre,
            parent=self,
        )

    @property
    def chargement(self) -> presentation_chargement.Chargement | None:
        """L'artiste à l'écran (`Chargeur`, seul à l'écrire)."""
        return self.chargeur.chargement

    def charger(self, nom: str) -> None:
        self.chargeur.charger(nom)

    def _relier(self) -> None:
        self.chargeur.demande.connect(self._sur_demande)
        self.chargeur.arrive.connect(self._sur_chargement)
        self.chargeur.absent.connect(self._sur_absent)
        self.chargeur.echec.connect(self._sur_echec_chargement)
        self.barre.artiste_demande.connect(self.chargeur.charger)
        self.barre.b_ajout.clicked.connect(lambda _: self._ouvrir_ajout())
        self.barre.b_base.clicked.connect(lambda _: self._ouvrir_base())
        self.cartouche.formations_cliquees.connect(self.panneaux.ouvrir_formations)
        self.panneaux.fiche_demandee.connect(self._ouvrir_fiche_par_id)
        self.runs.discographie_finie.connect(lambda: self.panneaux.verifier_nouveautes(force=True))
        self.flux.vue_demandee.connect(lambda album: self._basculer_vue(album=album))
        self.flux.recherche_table.textChanged.connect(lambda _: self._appliquer_filtre())
        self.flux.menu_filtre.filtre_change.connect(self._appliquer_filtre)
        self.flux.menu_filtre.affichage_change.connect(self._sur_affichage)
        QShortcut(QKeySequence.StandardKey.Find, self, activated=self.flux.chercher)
        self.modele.selection_changee.connect(self._rafraichir_pied)
        self.modele.selection_changee.connect(self.flux.rafraichir_infobulles)
        self.proxy.filtre_change.connect(self._rafraichir_pied)
        self.proxy.rowsInserted.connect(self._rafraichir_pied)
        self.proxy.modelReset.connect(self._rafraichir_pied)
        self.pied.portee_changee.connect(lambda _: self._rafraichir_pied())
        self.pied.manque_demande.connect(lambda _: self._appliquer_filtre())
        self.vue.courante.connect(self._sur_ligne_courante)
        self.vue.ouvrir.connect(self._montrer_fiche)
        self.vue.ouvrir_fenetre.connect(self._fiche_detachee)
        self.vue.desactiver.connect(self._desactiver)
        self.vue.menu_ligne.connect(self._menu_ligne)
        self.vue.entete.colonnes_changees.connect(lambda: self.vue.sauver(self.reglages))
        self.vue_albums.menu_album.connect(self._menu_album)
        self._relier_fiche(self.fiche)
        self.gestes.modifie.connect(self.chargeur.relire)
        self.gestes.dit.connect(lambda texte: self.statusBar().showMessage(texte, 8000))

    def _relier_fiche(self, vue: VueFiche) -> None:
        vue.geste_demande.connect(self.gestes.sur_geste)
        vue.saisie_demandee.connect(lambda ligne: self.gestes.saisir(ligne.track))

    # ── artistes ─────────────────────────────────────────────────────────────
    def _charger_liste_artistes(self) -> None:
        en_fond(
            self.runtime.data_manager.resume_des_artistes,
            self.barre.definir_artistes,
            nom="qt:artistes",
        )

    def _sur_demande(self, nom: str) -> None:
        self.barre.recherche.setText(nom)
        self.barre.recherche.setEnabled(False)
        self.statusBar().showMessage(f"Chargement de {nom}…")

    def _fin_de_demande(self) -> None:
        self.barre.recherche.setEnabled(True)
        self.statusBar().clearMessage()

    def _sur_echec_chargement(self, message: str) -> None:
        self._fin_de_demande()
        QMessageBox.warning(self, "Chargement impossible", message)

    def _sur_absent(self, nom: str) -> None:
        self._fin_de_demande()
        r = QMessageBox.question(
            self, "Artiste absent", f"« {nom} » n'est pas en base. L'ajouter ?"
        )
        if r == QMessageBox.StandardButton.Yes:
            self._ouvrir_ajout(nom)

    def _sur_chargement(self, c, relecture: bool) -> None:
        if relecture:
            # La barre d'état garde le compte rendu du geste qui a fait relire.
            anciens = {ligne.id for ligne in self.modele.lignes}
            nouveaux = {ligne.id for ligne in c.lignes}
            if anciens <= nouveaux:
                # Rafraîchissement après un run : tri, filtre, sélection et
                # défilement restent ; seules les lignes changent.
                self.modele.remplacer(c.lignes)
            else:
                self.modele.charger(c.lignes, garder_selection=True)
            self._rafraichir_fiches()
        else:
            self._fin_de_demande()
            self.modele.charger(c.lignes)
            colonne_triee_par_defaut(self.vue)
            self.fiche.afficher(None)
            self.panneaux.verifier_nouveautes()
        self.projets = None
        self.panneaux.compter_formations()
        self.panneaux.compter_decisions()
        if self.en_vue_album:
            self._charger_albums()
        self.cartouche.afficher(c.cartouche, c.artist.image_path)
        self.setWindowTitle(f"théRAPie — {c.artist.name}")
        self.reglages.setValue("artiste", c.artist.name)
        global_ = presentation_pied.calculer(c.lignes, c.lignes, Portee.GLOBAL)
        self.reglages.setValue(
            f"pourcentages/{_cle_de_nom(c.artist.name)}", global_.texte_pourcentage
        )
        self._etat_boutons()
        self._rafraichir_pied()

    def _rafraichir_fiches(self) -> None:
        """Les fiches ouvertes suivent la base : le geste qu'on vient d'y faire doit
        s'y voir. Celle d'un morceau supprimé se ferme."""
        par_id = {ligne.id: ligne for ligne in self.modele.lignes if ligne.id is not None}
        if self.fiche.ligne is not None:
            self.fiche.afficher(par_id.get(self.fiche.ligne.id))
        for f in list(self._fenetres_fiche):
            ligne = par_id.get(f.vue.ligne.id)
            if ligne is None:
                f.close()
            else:
                f.vue.afficher(ligne)

    def _afficher_vide(self) -> None:
        self.cartouche.afficher(None)
        self._etat_boutons()
        self._rafraichir_pied()

    def _etat_boutons(self) -> None:
        charge = self.chargement is not None
        self.flux.activer(charge)
        self.panneaux.activer(charge)

    def _ouvrir_ajout(self, nom: str = "") -> None:
        d = DialogueAjout(self.runtime, self.barre.artistes, self)
        if nom:
            d.saisie.setText(nom)
            d._suggerer(nom)
        d.ouvrir.connect(self.charger)
        d.ajoute.connect(lambda n: (self._charger_liste_artistes(), self.charger(n)))
        d.exec()

    def _ouvrir_base(self) -> None:
        d = FenetreArtistes(
            self.runtime,
            self.barre.artistes,
            self._pourcentages(),
            self._sauvegarder_base,
            self,
            occupe=lambda: self.taches.occupe,
        )
        d.ouvrir.connect(self.charger)
        d.ajouter.connect(lambda: QTimer.singleShot(0, self._ouvrir_ajout))
        d.supprime.connect(self._sur_artiste_supprime)
        d.exec()

    def _pourcentages(self) -> dict[str, str]:
        """Le dernier pourcentage connu de chaque artiste (noté au chargement)."""
        self.reglages.beginGroup("pourcentages")
        try:
            return {
                _nom_de_cle(cle): str(self.reglages.value(cle)) for cle in self.reglages.childKeys()
            }
        finally:
            self.reglages.endGroup()

    @staticmethod
    def _sauvegarder_base(nom: str):
        """Sauvegarde de la base AVANT une suppression (règle des données)."""
        from src.utils.database_backup import get_backup_manager

        return get_backup_manager().create_backup(f"suppression_artiste_{nom}")

    @staticmethod
    def _sauvegarder_avant(operation: str):
        from src.utils.database_backup import get_backup_manager

        return get_backup_manager().create_backup(operation)

    def _sur_artiste_supprime(self, nom: str) -> None:
        self.reglages.remove(f"pourcentages/{_cle_de_nom(nom)}")
        if self.chargement is not None and self.chargement.artist.name == nom:
            self.chargeur.vider()
            self.modele.charger([])
            self.reglages.remove("artiste")
            self._afficher_vide()
        self._charger_liste_artistes()

    # ── filtre, pied ─────────────────────────────────────────────────────────
    def _appliquer_filtre(self) -> None:
        manque = next((c for c, b in self.pied.compteurs.items() if b.isChecked()), None)
        self.proxy.definir_filtre(self.flux.filtre(manque))

    def _sur_affichage(self) -> None:
        self.vue.affichage.lignes_colorees = self.flux.menu_filtre.a_couleurs.isChecked()
        self.vue.affichage.badges = self.flux.menu_filtre.a_badges.isChecked()
        self.vue.viewport().update()

    def _rafraichir_pied(self, *_) -> None:
        if self.chargement is None:
            self.pied.afficher(None, "Aucun artiste chargé")
            return
        self.pied.bouton_portee.setVisible(not self.en_vue_album)
        if self.en_vue_album:
            # Le pied de la vue Album suivra ses colonnes (à définir) ; pour
            # l'instant il dit ce qui est montré.
            self.pied.afficher(None, presentation_albums.resume(self.vue_albums.albums))
            return
        visibles = self.proxy.lignes_visibles()
        p = presentation_pied.calculer(self.modele.lignes, visibles, self.pied.portee)
        self.pied.afficher(p, presentation_pied.texte_selection(self.modele.selection, visibles))

    # ── vue Album ────────────────────────────────────────────────────────────
    @property
    def en_vue_album(self) -> bool:
        return self.pile.currentWidget() is self.vue_albums

    def _basculer_vue(self, *, album: bool) -> None:
        self.flux.montrer_la_vue(album=album)
        self.pile.setCurrentWidget(self.vue_albums if album else self.vue)
        self.reglages.setValue("vue", "album" if album else "titre")
        if album and self.chargement is not None:
            self._charger_albums()
        self._rafraichir_pied()

    def _charger_albums(self) -> None:
        c = self.chargement
        if c is None:
            return
        if self.projets is not None:
            self._afficher_albums()
            return
        artist_id = c.artist.id

        def lus(projets) -> None:
            if not self.chargeur.est_charge(artist_id):
                return
            self.projets = projets
            self._afficher_albums()

        en_fond(
            lambda: self.runtime.data_manager.get_projets_for_artist(artist_id),
            lus,
            lambda message: QMessageBox.warning(self, "Vue Album", message),
            nom="qt:projets",
        )

    def _afficher_albums(self) -> None:
        self.vue_albums.charger(
            presentation_albums.construire(self.projets or [], self.modele.lignes)
        )
        self._rafraichir_pied()

    def _menu_album(self, album, position) -> None:
        menu = QMenu(self)
        menu.addAction(
            "Voir ses titres",
            lambda: (
                self._basculer_vue(album=False),
                self.flux.recherche_table.setText(
                    album.titre if album.rang == presentation_albums.RANG_PROJET else ""
                ),
            ),
        )
        menu.exec(position)

    # ── fiche ────────────────────────────────────────────────────────────────
    def _sur_ligne_courante(self, ligne) -> None:
        if self.dock.isVisible():
            self.fiche.afficher(ligne)

    def _montrer_fiche(self, ligne) -> None:
        self.dock.show()
        self.dock.raise_()
        self.fiche.afficher(ligne)

    def _fiche_detachee(self, ligne) -> None:
        f = FenetreFiche(ligne, self, self._contexte_versions, gestes_fiche.decisions_de)
        self._relier_fiche(f.vue)
        self._fenetres_fiche.append(f)
        f.finished.connect(lambda _: self._fenetres_fiche.remove(f))
        f.show()

    def _ouvrir_fiche_par_id(self, track_id: int) -> None:
        ligne = next((x for x in self.modele.lignes if x.id == track_id), None)
        if ligne is not None:
            self._fiche_detachee(ligne)

    def _contexte_versions(self, track) -> tuple[list, list]:
        """Les éditions de la fiche (base) et les fiches chargées, pour
        l'onglet Versions. Une requête courte : lue sur le fil de l'interface."""
        editions = self.runtime.data_manager.get_track_editions(track.id) if track.id else []
        return editions, [ligne.track for ligne in self.modele.lignes]

    def _menu_ligne(self, ligne, position) -> None:
        menu = QMenu(self)
        menu.addAction("Voir la fiche", lambda: self._montrer_fiche(ligne))
        menu.addAction("Ouvrir dans une fenêtre", lambda: self._fiche_detachee(ligne))
        if ligne.id is not None:
            texte = "Réactiver ce morceau" if ligne.desactive else "Désactiver ce morceau"
            menu.addAction(texte, lambda: self._desactiver([ligne.id], not ligne.desactive))
        t = ligne.track
        liens = [
            ("Ouvrir sur Genius", t.genius_url),
            (
                "Ouvrir sur Spotify",
                f"https://open.spotify.com/track/{t.spotify_id}" if t.spotify_id else None,
            ),
            ("Ouvrir sur YouTube", t.youtube_url),
        ]
        if any(url for _, url in liens):
            menu.addSeparator()
            for texte, url in liens:
                if url:
                    menu.addAction(texte, lambda u=url: QDesktopServices.openUrl(QUrl(u)))
        if ligne.id is not None:
            self.gestes.completer_le_menu(
                menu, t, self.runtime.data_manager.get_track_releases(ligne.id)
            )
            if len(self.modele.selection) == 2:
                fusion = menu.addAction("Fusionner les 2 titres cochés (version CustomTkinter)")
                fusion.setEnabled(False)
        menu.exec(position)

    # ── désactivation ────────────────────────────────────────────────────────
    def _desactiver(self, ids: list, desactiver: bool) -> None:
        """Même mémoire que la GUI CustomTkinter (`DisabledTracksManager`, par
        artiste). Rappel du projet : désactiver APRÈS les runs, jamais avant."""
        c = self.chargement
        if c is None:
            return
        nom = c.artist.name
        memoire = self.runtime.disabled
        geste = memoire.desactiver_a_la_main if desactiver else memoire.reactiver_a_la_main
        apres: list[set[int]] = []
        if not ecrire(
            self,
            self.runtime.data_manager.db_path,
            nom,
            lambda: apres.append(geste(nom, ids)),
        ):
            return
        actuels = apres[0]
        self.modele.remplacer(c.avec_desactives(actuels))
        self.cartouche.afficher(c.cartouche, c.artist.image_path)
        self._rafraichir_pied()

    # ── préférences, fermeture ───────────────────────────────────────────────
    def _restaurer(self) -> None:
        geometrie = self.reglages.value("fenetre/geometrie")
        if geometrie is not None:
            self.restoreGeometry(geometrie)
        etat = self.reglages.value("fenetre/etat")
        if etat is not None:
            self.restoreState(etat)
        self.vue.restaurer(self.reglages)
        self.vue_albums.restaurer(self.reglages)
        if self.reglages.value("vue") == "album":
            self._basculer_vue(album=True)
        artiste = self.reglages.value("artiste")
        if artiste:
            QTimer.singleShot(0, lambda: self.charger(str(artiste)))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        colorer_barre_titre(self, TOKENS["cadre"], TOKENS["texte_sur_accent"])

    def closeEvent(self, event) -> None:
        if not self.fermeture.peut_fermer():
            event.ignore()
            return
        self.reglages.setValue("fenetre/geometrie", self.saveGeometry())
        self.reglages.setValue("fenetre/etat", self.saveState())
        self.vue.sauver(self.reglages)
        self.vue_albums.sauver(self.reglages)
        self.fermeture.ranger()
        event.accept()
