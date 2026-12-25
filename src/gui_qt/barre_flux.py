"""La barre des flux : un bouton par étape, son menu de portée (mémorisé), le mode du
Run Complet ; puis la recherche dans la table, le filtre et la bascule Titre / Album.

Elle dit ce qui est DEMANDÉ (`flux_demande`, `cycle_demande`) ; `runs_de_la_fenetre`
le met en file et lui rend l'état des runs.
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import QSettings, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup
from PyQt6.QtWidgets import QHBoxLayout, QLineEdit, QMenu, QPushButton, QToolButton, QWidget

from src.gui_qt import icones
from src.gui_qt.menu_filtre import MenuFiltre
from src.gui_qt.theme import TOKENS
from src.gui_qt.widgets import BoutonFlux, bouton_icone
from src.presentation import runs
from src.presentation.filtres import Filtre
from src.presentation.runs import PorteeFlux

#: (clé, libellé, icône). Ordre de la barre des flux (maquettes du 2026-11-21) :
#: Run Complet d'abord ; plus de bouton Certifications — le run certifs de
#: l'artiste passe par Run Complet, la fenêtre des certifs par la barre du haut.
CYCLE = ("cycle", "Run Complet", "player-track-next")
FLUX = (
    ("disco", "Discographie", "playlist-add"),
    ("identite", "Identité", "id"),
    ("credits", "Crédits & Paroles", "list-details"),
    ("enrich", "Données Tech.", "ruler-measure"),
    ("streams", "Streams", "chart-bar-popular"),
)

#: Cases du menu d'un bouton de flux : (attribut de `PorteeFlux`, libellé,
#: infobulle). None = séparateur.
_CASES_PORTEE = (
    (
        "selection",
        "Titres sélectionnés",
        "Seulement les titres cochés dans la table (Identité, Crédits, Données Tech., Streams).",
    ),
    (
        "desactives",
        "Titres désactivés",
        "Inclure aussi les titres désactivés (Identité, Crédits, Données Tech., Streams).",
    ),
    None,
    ("manquants", "Manquants", "Les morceaux auxquels il manque la donnée de ce flux."),
    ("echecs", "Échecs", "Les morceaux qu'une source n'a pas servis au dernier passage."),
    ("tout", "Tout", "Tous les morceaux, sans forcer les valeurs déjà là."),
    None,
    ("forcer", "Forcer", "Redemander ce qui est déjà là (Identité, Crédits, Données Tech.)."),
)


class BarreFlux(QHBoxLayout):
    #: (clé, libellé) d'une étape à lancer sur l'artiste chargé.
    flux_demande = pyqtSignal(str, str)
    cycle_demande = pyqtSignal()
    nouveautes_demandees = pyqtSignal()
    #: Vrai = la vue Album.
    vue_demandee = pyqtSignal(bool)

    def __init__(self, reglages: QSettings, coches: Callable[[], set], fenetre: QWidget) -> None:
        super().__init__()
        self.reglages = reglages
        #: Les ID des titres cochés dans la table.
        self.coches = coches
        self.fenetre = fenetre
        self.boutons: dict[str, BoutonFlux] = {}
        self.portees: dict[str, PorteeFlux] = {}
        self.actions_portee: dict[str, dict[str, QAction]] = {}
        cle, libelle, icone = CYCLE
        b = BoutonFlux(libelle, icone, sur_accent=True)
        b.avec_menu(self._menu_complet())
        b.clicked.connect(lambda _: self.cycle_demande.emit())
        self.boutons[cle] = b
        self.addWidget(b)
        self.addSpacing(12)
        for cle, libelle, icone in FLUX:
            b = BoutonFlux(libelle, icone)
            self.portees[cle] = self._portee_memorisee(cle)
            b.avec_menu(self._menu_portee(cle))
            b.clicked.connect(lambda _=False, c=cle, l_=libelle: self.flux_demande.emit(c, l_))
            self.boutons[cle] = b
            self._infobulle_flux(cle)
            self.addWidget(b)
        self.boutons["cycle"].setObjectName("accent")
        self.addSpacing(12)
        self.b_export = QPushButton(icones.icone("file-export", TOKENS["accent"], 22), "  Export")
        self.b_export.setMinimumHeight(44)
        self.b_export.setEnabled(False)
        self.b_export.setToolTip("Export — fenêtre à venir (version CustomTkinter)")
        self.addWidget(self.b_export)
        self.addStretch()
        self.recherche_table = QLineEdit()
        self.recherche_table.setPlaceholderText("Rechercher un titre (Ctrl+F)")
        self.recherche_table.setClearButtonEnabled(True)
        self.recherche_table.setMinimumWidth(180)
        self.recherche_table.setMaximumWidth(300)
        self.addWidget(self.recherche_table)
        self.b_filtre = bouton_icone("filter", "Filtres • Affichage")
        self.b_filtre.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu_filtre = MenuFiltre(self.fenetre)
        self.b_filtre.setMenu(self.menu_filtre)
        self.addWidget(self.b_filtre)
        self.b_titre = QToolButton()
        self.b_titre.setText("Titre")
        self.b_album = QToolButton()
        self.b_album.setText("Album")
        for b in (self.b_titre, self.b_album):
            b.setObjectName("bascule")
            b.setCheckable(True)
            b.setMinimumHeight(44)
            self.addWidget(b)
        self.b_titre.setChecked(True)
        self.b_titre.setToolTip("Vue Titre : un morceau par ligne")
        self.b_album.setToolTip("Vue Album : un projet par ligne, ses éditions dépliables")
        self.b_titre.clicked.connect(lambda: self.vue_demandee.emit(False))
        self.b_album.clicked.connect(lambda: self.vue_demandee.emit(True))

    # ── menus des runs ───────────────────────────────────────────────────────
    def _portee_memorisee(self, cle: str) -> PorteeFlux:
        valeurs = {
            k: self.reglages.value(f"runs/{cle}/{k}")
            for k in PorteeFlux().en_texte()
            if self.reglages.value(f"runs/{cle}/{k}") is not None
        }
        return PorteeFlux.depuis_texte(valeurs)

    def _memoriser_portee(self, cle: str) -> None:
        for k, v in self.portees[cle].en_texte().items():
            self.reglages.setValue(f"runs/{cle}/{k}", v)

    def _menu_portee(self, cle: str) -> QMenu:
        menu = QMenu(self.fenetre)
        menu.setToolTipsVisible(True)
        actions: dict[str, QAction] = {}
        if cle == "disco":
            # La discographie relit tout l'artiste : pas de portée par titre, mais
            # ce qu'elle va chercher (options de la fenêtre CustomTkinter).
            self.options_disco: dict[str, bool] = {}
            for case in runs.CASES_DISCO:
                a = QAction(case.libelle, menu)
                a.setCheckable(True)
                a.setToolTip(case.infobulle)
                oui = self.reglages.value(f"runs/disco/{case.cle}", case.defaut)
                self.options_disco[case.cle] = oui in (True, "true")
                a.setChecked(self.options_disco[case.cle])
                a.toggled.connect(lambda oui, k=case.cle: self._sur_option_disco(k, oui))
                actions[case.cle] = a
                menu.addAction(a)
            menu.addSeparator()
            self.a_nouveautes = menu.addAction(
                "Voir les nouveaux titres", self.nouveautes_demandees.emit
            )
            self.a_nouveautes.setEnabled(False)
            self.actions_portee[cle] = actions
            return menu
        for case in _CASES_PORTEE:
            if case is None:
                menu.addSeparator()
                continue
            attribut, libelle, infobulle = case
            if attribut == "selection" and cle not in runs.ETAPES_PAR_FICHES:
                continue
            if attribut == "forcer" and cle not in runs.ETAPES_FORCABLES:
                continue
            if attribut in ("manquants", "echecs", "tout") and cle not in runs.ETAPES_RESTREINTES:
                continue
            a = QAction(libelle, menu)
            a.setCheckable(True)
            a.setToolTip(infobulle)
            a.setEnabled(attribut not in runs.OPTIONS_A_VENIR)
            a.toggled.connect(lambda oui, c=cle, k=attribut: self._sur_case_portee(c, k, oui))
            actions[attribut] = a
            menu.addAction(a)
        self.actions_portee[cle] = actions
        self._cocher_portee(cle)
        return menu

    def _sur_option_disco(self, cle: str, oui: bool) -> None:
        self.options_disco[cle] = oui
        self.reglages.setValue(f"runs/disco/{cle}", oui)
        self._infobulle_flux("disco")

    def _cocher_portee(self, cle: str) -> None:
        valeurs = self.portees[cle].en_texte()
        for k, a in self.actions_portee[cle].items():
            a.blockSignals(True)
            a.setChecked(bool(valeurs[k]) and a.isEnabled())
            a.blockSignals(False)

    def _sur_case_portee(self, cle: str, attribut: str, oui: bool) -> None:
        self.portees[cle] = self.portees[cle].avec(**{attribut: oui})
        self._cocher_portee(cle)
        self._memoriser_portee(cle)
        self._infobulle_flux(cle)

    def _infobulle_flux(self, cle: str) -> None:
        libelle = next(lib for c, lib, _ in FLUX if c == cle)
        if cle == "disco":
            portee, choix = runs.resume_disco(self.options_disco), "ce qu'elle va chercher"
        else:
            portee = runs.resume_portee(cle, self.portees[cle], len(self.coches()))
            choix = "les titres concernés"
        self.boutons[cle].setToolTip(
            f"Lancer « {libelle} » : {portee}.\nLa flèche choisit {choix}."
        )

    def rafraichir_infobulles(self, *_) -> None:
        for cle in self.portees:
            self._infobulle_flux(cle)

    def _menu_complet(self) -> QMenu:
        menu = QMenu(self.fenetre)
        menu.setToolTipsVisible(True)
        groupe = QActionGroup(menu)
        groupe.setExclusive(True)
        memorise = self.reglages.value("runs/cycle/mode", runs.ModeComplet.MANQUANTS_ECHECS.value)
        try:
            self.mode_complet = runs.ModeComplet(memorise)
        except ValueError:
            self.mode_complet = runs.ModeComplet.MANQUANTS_ECHECS
        if self.mode_complet in runs.MODES_A_VENIR:
            self.mode_complet = runs.ModeComplet.MANQUANTS_ECHECS
        infobulles = {
            runs.ModeComplet.MANQUANTS_ECHECS: "Le défaut : ce qui manque et ce qui a échoué.",
            runs.ModeComplet.ECHECS: "Seulement ce qu'une source n'a pas servi.",
            runs.ModeComplet.IGNORER_DELAIS: (
                "Redemander les « pas sur Spotify / Deezer / Apple » et les absences "
                "récentes avant leur délai, sans relire ce qui est déjà là."
            ),
            runs.ModeComplet.TOUT: "Tous les morceaux, sans forcer les valeurs déjà là.",
        }
        self._actions_complet: dict[runs.ModeComplet, QAction] = {}
        for mode, libelle in runs.LIBELLES_COMPLET.items():
            a = QAction(libelle, menu)
            a.setCheckable(True)
            a.setToolTip(infobulles[mode])
            a.setEnabled(mode not in runs.MODES_A_VENIR)
            a.setChecked(mode is self.mode_complet)
            a.triggered.connect(lambda _=False, m=mode: self._sur_mode_complet(m))
            groupe.addAction(a)
            menu.addAction(a)
            self._actions_complet[mode] = a
        return menu

    def _sur_mode_complet(self, mode: runs.ModeComplet) -> None:
        self.mode_complet = mode
        self.reglages.setValue("runs/cycle/mode", mode.value)

    # ── ce que la fenêtre et les runs lui disent ─────────────────────────────
    def activer(self, charge: bool) -> None:
        """Tout run va dans la file : un bouton chargé reste actif ; en cours, il
        ouvre la liste de tâches."""
        for b in self.boutons.values():
            b.setEnabled(charge or b.en_cours)

    def montrer_les_runs(self, en_cours: dict[str, object]) -> None:
        """`en_cours` : clé du bouton → sa tâche, pour l'artiste chargé."""
        for cle, b in self.boutons.items():
            t = en_cours.get(cle)
            if t is not None:
                pct = t.courant * 100 // t.total if t.total > 1 else None
                b.progression((pct or 0) / 100, f"{min(pct, 100)} %" if pct is not None else "…")
                b.setToolTip(" — ".join(x for x in (t.titre, t.etape, t.libelle) if x))
            elif b.en_cours:
                b.au_repos()
                if cle in self.portees:
                    self._infobulle_flux(cle)
                else:
                    b.setToolTip("Lancer toutes les étapes. La flèche choisit ce qui est relu.")

    def noter_nouveautes(self, n: int) -> None:
        """La pastille de Discographie : le nombre de titres absents de la base."""
        self.boutons["disco"].poser_pastille(n or None)
        self.a_nouveautes.setEnabled(bool(n))

    def montrer_la_vue(self, *, album: bool) -> None:
        self.b_titre.setChecked(not album)
        self.b_album.setChecked(album)

    def filtre(self, manque) -> Filtre:
        """Le filtre demandé ; l'icône s'allume quand des catégories sont cachées."""
        filtre = self.menu_filtre.filtre(self.recherche_table.text(), manque)
        self.b_filtre.setIcon(
            icones.icone(
                "filter", TOKENS["alerte"] if filtre.categories_reduites else TOKENS["accent"], 24
            )
        )
        return filtre

    def chercher(self) -> None:
        """Ctrl+F."""
        self.recherche_table.setFocus()
        self.recherche_table.selectAll()
