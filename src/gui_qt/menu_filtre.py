"""Le menu « Filtres • Affichage » de la table."""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QMenu, QWidget

from src.presentation.filtres import Filtre

#: Cases du filtre : (attribut de `Filtre`, libellé, inversée). None = séparateur.
#: « Titres uniques » est l'INVERSE de `version_alt` : cochée, elle RETIRE les
#: versions dérivées (décision utilisateur 2026-11-21). « Titres studio » ne retire
#: que les lives et les versions instrumentales d'un morceau en base (2026-12-19).
_CASES_FILTRE = (
    ("principal", "Titres principaux", False),
    ("feat", "Invités", False),
    ("secondaire", "Rôles secondaires", False),
    ("prod", "Productions", False),
    None,
    ("inedit", "Inédit", False),
    ("instrumental", "Instrumental", False),
    ("version_alt", "Titres uniques", True),
    ("hors_studio", "Titres studio", True),
    ("desactives", "Désactivés", False),
)


class MenuFiltre(QMenu):
    filtre_change = pyqtSignal()
    affichage_change = pyqtSignal()

    def __init__(self, fenetre: QWidget) -> None:
        super().__init__(fenetre)
        self.cases: dict[str, QAction] = {}
        self._cases_inversees: set[str] = set()
        for case in _CASES_FILTRE:
            if case is None:
                self.addSeparator()
                continue
            attribut, libelle, inversee = case
            a = QAction(libelle, self)
            a.setCheckable(True)
            a.setChecked(not inversee)
            a.toggled.connect(lambda _: self.filtre_change.emit())
            self.cases[attribut] = a
            if inversee:
                self._cases_inversees.add(attribut)
            self.addAction(a)
        self.addSeparator()
        self.a_couleurs = QAction("Afficher les lignes colorées", self)
        self.a_couleurs.setCheckable(True)
        self.a_couleurs.toggled.connect(lambda _: self.affichage_change.emit())
        self.a_badges = QAction("Afficher les badges", self)
        self.a_badges.setCheckable(True)
        self.a_badges.setChecked(True)
        self.a_badges.toggled.connect(lambda _: self.affichage_change.emit())
        self.addAction(self.a_couleurs)
        self.addAction(self.a_badges)

    def filtre(self, texte: str, manque) -> Filtre:
        """Le filtre des cases cochées, du texte cherché et du champ manquant choisi
        au pied."""
        cases = {k: a.isChecked() != (k in self._cases_inversees) for k, a in self.cases.items()}
        return Filtre(**cases, texte=texte, manque=manque)
