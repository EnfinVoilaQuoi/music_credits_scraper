"""Les PLANIFICATIONS (bouton ⏰ de la liste de tâches) : une ligne par commande qui
revient, les recettes proposées comprises. Cocher l'active ; chaque changement
s'enregistre aussitôt. Une commande libre se planifie par `taches planifier`."""

from __future__ import annotations

from dataclasses import replace

from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QGridLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from src.taches.planification import RECETTES, Planification, normaliser_fenetre
from src.taches.stockage import Stockage


class FenetrePlanifications(QDialog):
    def __init__(self, stockage: Stockage, parent=None) -> None:
        super().__init__(parent)
        self.stockage = stockage
        self.setWindowTitle("Planifications")
        self.resize(860, 260)
        couche = QVBoxLayout(self)
        aide = QLabel(
            "Les planifications partent quand l'app est ouverte. Une échéance passée app "
            "fermée donne une seule occurrence, au lancement suivant."
        )
        aide.setObjectName("discret")
        aide.setWordWrap(True)
        couche.addWidget(aide)
        self.grille = QGridLayout()
        couche.addLayout(self.grille)
        self.message = QLabel()
        self.message.setWordWrap(True)
        couche.addWidget(self.message)
        couche.addStretch()
        for colonne, titre in enumerate(
            ("Active", "Tous les", "Entre (23:00-07:00)", "Automatique", "Dernière", "")
        ):
            entete = QLabel(titre)
            entete.setObjectName("discret")
            self.grille.addWidget(entete, 0, colonne)
        self.lignes: dict[tuple[str, ...], dict] = {}
        en_place = stockage.planifications()
        connues = {p.args for p in en_place}
        proposees = [replace(r, active=False) for r in RECETTES if r.args not in connues]
        for p in [*en_place, *proposees]:
            self._ajouter_ligne(p)

    def _ajouter_ligne(self, p: Planification) -> None:
        rang = self.grille.rowCount()
        active = QCheckBox(p.titre)
        active.setChecked(p.active)
        active.setToolTip(" ".join(p.args))
        cadence = QSpinBox()
        cadence.setRange(1, 365)
        cadence.setSuffix(" j")
        cadence.setValue(p.cadence_j)
        fenetre = QLineEdit(p.fenetre or "")
        fenetre.setPlaceholderText("à toute heure")
        auto = QCheckBox()
        auto.setChecked(p.auto)
        auto.setToolTip("Échue pendant que l'app était fermée : part sans attendre « Lancer ».")
        derniere = QLabel(f"{p.derniere:%d/%m/%Y %H:%M}" if p.derniere else "jamais")
        retirer = QPushButton("Retirer")
        retirer.setEnabled(p.id is not None)
        widgets = (active, cadence, fenetre, auto, derniere, retirer)
        for colonne, w in enumerate(widgets):
            self.grille.addWidget(w, rang, colonne)
        self.lignes[p.args] = {
            "p": p,
            "active": active,
            "cadence": cadence,
            "fenetre": fenetre,
            "auto": auto,
            "retirer": retirer,
            "widgets": widgets,
        }
        active.toggled.connect(lambda _: self._enregistrer(p.args))
        auto.toggled.connect(lambda _: self._enregistrer(p.args))
        cadence.editingFinished.connect(lambda: self._enregistrer(p.args))
        fenetre.editingFinished.connect(lambda: self._enregistrer(p.args))
        retirer.clicked.connect(lambda: self._retirer(p.args))

    def _enregistrer(self, args: tuple[str, ...]) -> None:
        x = self.lignes[args]
        try:
            fenetre = normaliser_fenetre(x["fenetre"].text())
        except ValueError as e:
            self.message.setText(f"❌ {e}")
            return
        self.message.setText("")
        x["fenetre"].setText(fenetre or "")
        voulue = replace(
            x["p"],
            active=x["active"].isChecked(),
            cadence_j=x["cadence"].value(),
            fenetre=fenetre,
            auto=x["auto"].isChecked(),
        )
        if voulue == x["p"]:
            return
        x["p"] = self.stockage.planifier(voulue)
        x["retirer"].setEnabled(True)

    def _retirer(self, args: tuple[str, ...]) -> None:
        x = self.lignes.pop(args)
        self.stockage.deplanifier(x["p"].id)
        for w in x["widgets"]:
            w.hide()
