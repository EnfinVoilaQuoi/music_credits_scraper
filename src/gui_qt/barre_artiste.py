"""La barre du haut : ajout, base, recherche d'artiste et sa complétion, boutons des
fenêtres et de leurs pastilles, Menu. Elle ne décide rien : la fenêtre branche ses
boutons."""

from __future__ import annotations

from PyQt6.QtCore import QSettings, Qt, pyqtSignal
from PyQt6.QtGui import QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import (
    QCompleter,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QMenu,
    QToolButton,
    QWidget,
    QWidgetAction,
)

from src.gui_qt import icones
from src.gui_qt.theme import TOKENS
from src.gui_qt.widgets import BoutonPastille, bouton_icone
from src.presentation.artistes import ResumeArtiste, suggestions

INFOBULLE_FILE = "Liste de tâches : runs en cours, planifiés, en attente"

ROLE_NOM = Qt.ItemDataRole.UserRole + 10


class BarreArtiste(QHBoxLayout):
    #: Un nom validé dans la recherche (Entrée, ou un choix de la complétion).
    artiste_demande = pyqtSignal(str)

    def __init__(self, reglages: QSettings, fenetre: QWidget) -> None:
        super().__init__()
        self.reglages = reglages
        self.fenetre = fenetre
        self.artistes: list[ResumeArtiste] = []
        self.b_ajout = bouton_icone("plus", "Ajouter un artiste")
        self.b_base = bouton_icone("list-details", "Base de données • Artistes")
        self.recherche = QLineEdit()
        self.recherche.setPlaceholderText("Artiste")
        self.recherche.setClearButtonEnabled(True)
        self.recherche.addAction(
            icones.icone("search", TOKENS["texte_discret"]),
            QLineEdit.ActionPosition.TrailingPosition,
        )
        self._modele_completion = QStandardItemModel(self)
        self.completion = QCompleter(self._modele_completion, self)
        self.completion.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        # Le NOM est inséré, le détail seulement affiché : `QStandardItem` confond
        # EditRole et DisplayRole, d'où un rôle à part pour la complétion.
        self.completion.setCompletionRole(ROLE_NOM)
        self.recherche.setCompleter(self.completion)
        # À droite de la recherche (maquettes du 2026-11-21). Une pastille « ! »
        # dit qu'un cas attend ; les fenêtres pas encore portées sont grisées.
        self.b_formations = BoutonPastille(
            "users-group", "Alias • Formations — la pastille dit qu'un lien attend une décision"
        )
        self.b_certifs = BoutonPastille(
            "award", "Certifications — la pastille dit qu'une base attend sa mise à jour"
        )
        self.b_media = BoutonPastille("photo", "Media — fenêtre à venir (version CustomTkinter)")
        self.b_decisions = BoutonPastille(
            "alert-triangle", "Décisions • Erreurs — la pastille dit qu'un cas attend"
        )
        self.b_sante = BoutonPastille(
            "activity", "Santé des sources — la pastille dit qu'une source est cassée"
        )
        self.b_file = BoutonPastille("list-check", INFOBULLE_FILE)
        self.b_menu = BoutonPastille("settings", "Menu")
        self.b_menu.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.b_menu.setMenu(self._menu_general())
        for b in (self.b_media,):
            b.setEnabled(False)
        for w in (self.b_ajout, self.b_base):
            self.addWidget(w)
        self.addWidget(self.recherche, 1)
        for w in (self.b_formations, self.b_certifs, self.b_media, self.b_decisions):
            self.addWidget(w)
        self.addSpacing(48)
        for w in (self.b_sante, self.b_file, self.b_menu):
            self.addWidget(w)
        self.recherche.textEdited.connect(self.completer)
        self.recherche.returnPressed.connect(
            lambda: self.artiste_demande.emit(self.recherche.text())
        )
        self.completion.activated[str].connect(self.artiste_demande)

    def _menu_general(self) -> QMenu:
        """Le Menu (roue) : deux colonnes, comme la maquette. Seul « Debug » est
        branché ; « Mise à Jour » sera la mise à jour de l'APPLICATION."""
        menu = QMenu(self.fenetre)
        grille = QWidget()
        g = QGridLayout(grille)
        g.setContentsMargins(8, 8, 8, 8)
        entrees = (
            ("Thème", "Thème — à venir"),
            ("Emplacement", "Dossier d'écriture de l'application installée — à venir"),
            ("Debug", "Montre les outils de maintenance (fenêtre Certifications)"),
            ("Sources", "Les sources de chaque run — à venir"),
            ("Mise à Jour", "Mise à jour de l'application — à venir"),
            ("Paramètres", "Délais de relecture, réglages — à venir"),
        )
        self.entrees_menu: dict[str, QToolButton] = {}
        for i, (libelle, infobulle) in enumerate(entrees):
            b = QToolButton()
            b.setText(libelle)
            b.setToolTip(infobulle)
            b.setEnabled(False)
            b.setAutoRaise(True)
            self.entrees_menu[libelle] = b
            g.addWidget(b, i // 2, i % 2)
        debug = self.entrees_menu["Debug"]
        debug.setEnabled(True)
        debug.setCheckable(True)
        debug.setChecked(self.debug)
        debug.toggled.connect(lambda oui: self.reglages.setValue("debug", oui))
        action = QWidgetAction(menu)
        action.setDefaultWidget(grille)
        menu.addAction(action)
        return menu

    @property
    def debug(self) -> bool:
        """Le mode Debug du Menu, mémorisé."""
        return self.reglages.value("debug", False) in (True, "true")

    def definir_artistes(self, lignes) -> None:
        self.artistes = [ResumeArtiste.depuis_resume(d) for d in lignes]
        self.completer(self.recherche.text())

    def completer(self, texte: str) -> None:
        self._modele_completion.clear()
        for a in suggestions(texte, self.artistes, limite=15):
            item = QStandardItem(f"{a.nom}    —  {a.detail}")
            item.setData(a.nom, ROLE_NOM)
            self._modele_completion.appendRow(item)
