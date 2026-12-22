"""La CHRONOLOGIE : ce qui a tourné depuis hier soir, et ce qui vient, heure par
heure (durées de l'historique ; « ≥ » après une durée inconnue)."""

from __future__ import annotations

from datetime import datetime, timedelta

from PyQt6.QtGui import QBrush, QColor
from PyQt6.QtWidgets import QDialog, QLabel, QTreeWidget, QTreeWidgetItem, QVBoxLayout

from src.gui_qt.file_taches import FileTaches
from src.gui_qt.theme import TOKENS
from src.taches.estimation import Passage, en_clair
from src.taches.modele import A_REGARDER, Etat, Tache

PASSE = timedelta(hours=16)


def lignes(
    taches: list[Tache], passages: list[Passage], maintenant: datetime, libelles: dict[Etat, str]
) -> list[tuple[str, str, str, str, bool]]:
    """PUR. (heures, durée, titre, état, à regarder), dans l'ordre du temps."""
    sortie = []
    faites = [t for t in taches if t.finie and t.debut and t.fin and t.fin > maintenant - PASSE]
    for t in sorted(faites, key=lambda t: (t.debut, t.id)):
        duree = en_clair((t.fin - t.debut).total_seconds()).removeprefix("~")
        heures = f"{_heure(t.debut, maintenant)} – {t.fin:%H:%M}"
        sortie.append((heures, duree, t.titre, libelles[t.etat], t.etat in A_REGARDER))
    precedente_sure = True
    for p in passages:
        debut = ("" if p.tache.active or precedente_sure else "≥ ") + _heure(p.debut, maintenant)
        fin = f"{p.fin:%H:%M}" if p.sure else "?"
        duree = en_clair((p.fin - p.debut).total_seconds()) if p.sure else "inconnue"
        etat = "en cours" if p.tache.active else "à venir"
        sortie.append((f"{debut} – {fin}", duree, p.tache.titre, etat, False))
        precedente_sure = p.sure
    return sortie


def _heure(quand: datetime, maintenant: datetime) -> str:
    return f"{quand:%H:%M}" if quand.date() == maintenant.date() else f"{quand:%d/%m %H:%M}"


class FenetreChronologie(QDialog):
    def __init__(self, file: FileTaches, libelles: dict[Etat, str], parent=None) -> None:
        super().__init__(parent)
        self.file = file
        self.libelles = libelles
        self.setWindowTitle("Chronologie")
        self.resize(820, 520)
        self.fin = QLabel()
        self.fin.setObjectName("discret")
        self.arbre = QTreeWidget()
        self.arbre.setHeaderLabels(["HEURES", "DURÉE", "TÂCHE", "ÉTAT"])
        self.arbre.setRootIsDecorated(False)
        for i, largeur in enumerate((170, 90, 400)):
            self.arbre.setColumnWidth(i, largeur)
        couche = QVBoxLayout(self)
        couche.addWidget(self.fin)
        couche.addWidget(self.arbre, 1)
        self._vues: list = []
        file.changee.connect(self.relire)
        self.relire()

    def relire(self) -> None:
        vues = lignes(self.file.taches, self.file.passages(), self.file.horloge(), self.libelles)
        self.fin.setText(self.file.annonce_de_fin() or "Rien en file.")
        if vues == self._vues:
            return
        self._vues = vues
        self.arbre.clear()
        for *textes, a_regarder in vues:
            item = QTreeWidgetItem(self.arbre, textes)
            couleur = "alerte" if a_regarder else "texte"
            if textes[3] == "à venir":
                couleur = "texte_discret"
            for i in range(len(textes)):
                item.setForeground(i, QBrush(QColor(TOKENS[couleur])))
