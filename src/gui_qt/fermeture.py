"""Fermer l'app : ce qu'il faut finir ou ranger d'abord.

Le superviseur de la file vit DANS l'app : la fermer pendant un run demande quoi faire
(décision utilisateur 2026-12-18), et la fenêtre principale se cache le temps qu'il
finisse.
"""

from __future__ import annotations

from PyQt6.QtCore import QObject, Qt, QTimer
from PyQt6.QtWidgets import QDialog, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget

from src.gui_qt.file_taches import FileTaches
from src.gui_qt.pont import Taches
from src.taches.superviseur import Fermeture


class AttenteFermeture(QDialog):
    """La petite fenêtre qui attend la fin des runs. C'est la dernière ouverte : la
    fermer quittait l'app et laissait le run seul (2026-12-22) ; elle se réduit."""

    def __init__(self) -> None:
        super().__init__(None)
        self.prete = False
        self.setWindowTitle("théRAPie — fermeture")
        self.setWindowFlag(Qt.WindowType.WindowMinimizeButtonHint, True)

    def closeEvent(self, event) -> None:
        if self.prete:
            event.accept()
        else:
            event.ignore()
            self.showMinimized()

    def reject(self) -> None:  # Échap
        self.close()


class GardeDeFermeture(QObject):
    def __init__(self, file: FileTaches, taches: Taches, fenetre: QWidget) -> None:
        super().__init__(fenetre)
        self.file = file
        self.taches = taches
        self.fenetre = fenetre
        self.prete = False
        self.attente: AttenteFermeture | None = None

    def peut_fermer(self) -> bool:
        """Faux = la fermeture est refusée, ou elle attend et se refera seule."""
        if self.prete:
            return True
        if self._runs_a_finir():
            return False
        if self.taches.occupe:
            r = QMessageBox.question(
                self.fenetre,
                "Run en cours",
                "Un run est en cours. Fermer l'arrête à la fin du morceau en cours "
                "(jusqu'à 8 s d'attente). Fermer quand même ?",
            )
            if r != QMessageBox.StandardButton.Yes:
                return False
        return not self._file_a_fermer()

    def ranger(self) -> None:
        """La fenêtre se ferme : les traitements de l'app et la file s'arrêtent."""
        self.taches.fermer()
        self.file.fermer_minuterie()
        if self.file.hote is not None and not self.file.hote.fini.is_set():
            self.file.hote.fermer(Fermeture.APRES_COURANTE)  # rien ne tourne : sort au tour

    def _runs_a_finir(self) -> bool:
        """Le superviseur vit dans l'app : la fermer pendant un run demande quoi
        faire (décision utilisateur 2026-12-18). Vrai = la fermeture attend."""
        hote = self.file.hote
        if hote is None or not self.file.actives():
            return False
        if self.attente is not None:
            return True
        titres = ", ".join(f"« {t.titre} »" for t in self.file.actives())
        boite = QMessageBox(
            QMessageBox.Icon.Question,
            "Runs en cours",
            f"En cours : {titres}.\n\nFermer l'app arrête le superviseur de la file.",
            parent=self.fenetre,
        )
        b_apres = boite.addButton(
            "Fermer après la tâche en cours", QMessageBox.ButtonRole.AcceptRole
        )
        b_maintenant = boite.addButton(
            "Arrêter proprement maintenant", QMessageBox.ButtonRole.DestructiveRole
        )
        boite.addButton("Annuler", QMessageBox.ButtonRole.RejectRole)
        boite.exec()
        choix = boite.clickedButton()
        if choix not in (b_apres, b_maintenant):
            return True
        mode = Fermeture.MAINTENANT if choix is b_maintenant else Fermeture.APRES_COURANTE
        hote.fermer(mode)
        self._attendre(mode)
        return True

    def _file_a_fermer(self) -> bool:
        """Aucun run, mais une session ouverte (code figé, contrôle des verdicts) :
        la fermeture attend qu'elle soit rangée. Sans cela, l'app sortait au bout de
        8 s en laissant le contrôle tourner et le code figé en place (2026-12-22)."""
        hote = self.file.hote
        if hote is None or hote.fini.is_set() or hote.sup.session is None:
            return False
        if self.attente is None:
            hote.fermer(Fermeture.APRES_COURANTE)
            self._attendre(None)
        return True

    def _attendre(self, mode: Fermeture | None) -> None:
        """Une petite fenêtre reste jusqu'à la fin des runs (et de la fin de run),
        puis l'app se ferme. La fenêtre principale se cache."""
        d = AttenteFermeture()
        couche = QVBoxLayout(d)
        quoi = {
            None: "La file se range (quelques secondes)…",
            Fermeture.MAINTENANT: "Arrêt propre demandé (entre deux morceaux)…",
            Fermeture.APRES_COURANTE: "La tâche en cours va au bout, puis la fin de run…",
        }[mode]
        texte = QLabel(f"{quoi}\nL'app se fermera ensuite. La croix réduit cette fenêtre.")
        couche.addWidget(texte)
        if mode is Fermeture.APRES_COURANTE:
            b = QPushButton("Arrêter proprement maintenant")
            b.clicked.connect(lambda: self.file.hote.fermer(Fermeture.MAINTENANT))
            b.clicked.connect(lambda: b.setEnabled(False))
            couche.addWidget(b)
        self.attente = d
        d.show()
        self.fenetre.hide()
        minuterie = QTimer(d)

        def verifier() -> None:
            if self.file.hote.fini.is_set():
                minuterie.stop()
                self.prete = True
                d.prete = True
                d.close()
                self.fenetre.close()

        minuterie.timeout.connect(verifier)
        minuterie.start(500)
