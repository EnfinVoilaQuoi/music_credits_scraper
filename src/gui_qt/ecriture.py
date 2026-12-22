"""Les écritures faites DANS l'app (panneau Décisions, formations, désactiver,
supprimer) passent par le verrou d'écrivain : un run en cours sur le même artiste
les réécrirait (`persistence.ecrivain`)."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps

from PyQt6.QtWidgets import QMessageBox, QWidget

from src.persistence.ecrivain import BaseOccupee, geste


def ecrire(parent: QWidget, db_path, artiste: str, action: Callable[[], object]) -> bool:
    """Fait `action`, ou dit pourquoi pas maintenant. Jamais de boîte de dialogue dans
    `action` : un run qui démarre attendrait la réponse."""
    try:
        with geste(db_path, artiste):
            action()
    except BaseOccupee as e:
        QMessageBox.information(parent, "Un run est en cours", str(e))
        return False
    return True


def geste_d_ecriture(methode):
    """Pour une méthode d'une fenêtre qui porte `dm` et `nom_artiste`."""

    @wraps(methode)
    def protegee(self, *args):
        ecrire(self, self.dm.db_path, self.nom_artiste, lambda: methode(self, *args))

    return protegee
