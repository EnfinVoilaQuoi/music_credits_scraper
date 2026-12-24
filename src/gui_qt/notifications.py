"""Les notifications Windows : ce qui attend un humain, et la fin de la file. Rien
quand l'app est devant lui : il le voit déjà."""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import QObject
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon

from src.gui_qt.centre_taches import LIBELLES
from src.gui_qt.file_taches import FileTaches
from src.taches.modele import A_REGARDER, Origine, Tache


def _app_devant() -> bool:
    return QApplication.activeWindow() is not None


class Notifications(QObject):
    """`montrer(titre, texte)` est injectable (tests)."""

    def __init__(
        self,
        file: FileTaches,
        icone: QIcon,
        ouvrir: Callable[[], None],
        *,
        montrer: Callable[[str, str], None] | None = None,
        app_devant: Callable[[], bool] = _app_devant,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.file = file
        self.app_devant = app_devant
        self._icone = icone
        self._ouvrir = ouvrir
        self._zone: QSystemTrayIcon | None = None
        self.montrer = montrer or self._montrer
        self._finies = 0
        file.terminee.connect(self._fin)
        file.attend_humain.connect(self._defi)

    def _montrer(self, titre: str, texte: str) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        if self._zone is None:  # l'icône n'apparaît qu'à la première notification
            self._zone = QSystemTrayIcon(self._icone, self)
            self._zone.setToolTip("théRAPie — liste de tâches")
            self._zone.messageClicked.connect(self._ouvrir)
            self._zone.activated.connect(lambda _: self._ouvrir())
            self._zone.show()
        self._zone.showMessage(titre, texte, self._icone)

    def _dire(self, titre: str, texte: str) -> None:
        if not self.app_devant():
            self.montrer(titre, texte)

    def _defi(self, tache: Tache) -> None:
        self._dire("Un défi Cloudflare vous attend", f"{tache.titre} : fenêtre au premier plan.")

    def _fin(self, tache: Tache) -> None:
        if tache.args[:1] == ("fin-de-run",):
            return
        self._finies += 1
        reste = len(self.file.actives()) + len(self.file.sections()["attente"])
        if tache.etat in A_REGARDER:
            self._dire(f"À regarder : {tache.titre}", LIBELLES[tache.etat])
        elif not reste and (self._finies > 1 or tache.origine is Origine.MANUELLE):
            n = self._finies
            self._dire("File terminée", tache.titre if n == 1 else f"{n} tâches finies.")
        if not reste:
            self._finies = 0
