"""L'artiste chargé, et lui seul : le lire en fond, le relire après une écriture,
et écarter une réponse arrivée trop tard.

La fenêtre AFFICHE ce que `arrive` lui donne ; les runs, les pastilles et les gestes
lisent `chargement` ici.
"""

from __future__ import annotations

from PyQt6.QtCore import QObject, pyqtSignal

from src.gui_qt.pont import en_fond
from src.presentation import chargement as presentation_chargement


class Chargeur(QObject):
    #: Un chargement est demandé (le nom) : la recherche se ferme jusqu'à sa réponse.
    demande = pyqtSignal(str)
    #: (Chargement, relecture) : relecture = le même artiste, relu après une écriture.
    arrive = pyqtSignal(object, bool)
    #: L'artiste demandé n'est pas en base.
    absent = pyqtSignal(str)
    echec = pyqtSignal(str)

    def __init__(self, runtime, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.runtime = runtime
        self.chargement: presentation_chargement.Chargement | None = None
        self._numero = 0  # de la dernière demande, chargement ou relecture
        self._charge = 0  # du dernier CHARGEMENT demandé
        self._recu = 0  # de la dernière réponse affichée

    @property
    def nom(self) -> str | None:
        """Le nom de l'artiste chargé."""
        return self.chargement.artist.name if self.chargement is not None else None

    def est_charge(self, artist_id) -> bool:
        """Une réponse lue en fond vaut-elle encore pour l'écran ?"""
        return self.chargement is not None and self.chargement.artist.id == artist_id

    def vider(self) -> None:
        self.chargement = None

    def charger(self, nom: str) -> None:
        nom = (nom or "").strip()
        if not nom:
            return
        self._numero += 1
        self._charge = numero = self._numero
        self.demande.emit(nom)
        en_fond(
            lambda: presentation_chargement.charger(self.runtime, nom),
            lambda c: self._recevoir(c, nom, numero),
            lambda message: self._sur_echec(message, numero),
            nom="qt:charger-artiste",
        )

    def recharger(self, nom: str) -> None:
        self._numero += 1
        numero = self._numero
        en_fond(
            lambda: presentation_chargement.charger(self.runtime, nom),
            lambda c: self._recevoir(c, nom, numero, relecture=True),
            nom="qt:recharger-artiste",
        )

    def relire(self) -> None:
        """Les écritures d'un run ou d'un geste sont relues : la table se rafraîchit
        SANS perdre tri, filtre, sélection ni défilement."""
        if self.nom is not None:
            self.recharger(self.nom)

    def _sur_echec(self, message: str, numero: int) -> None:
        if numero == self._charge:
            self.echec.emit(message)

    def _recevoir(self, c, nom: str, numero: int, *, relecture: bool = False) -> None:
        if relecture:
            # Arrivée après un changement d'artiste, elle ramenait seule l'écran à
            # l'ancien (R5, 2026-12-25) ; après une suppression, elle le rouvrait ;
            # après une relecture plus récente, elle remontrait l'état d'avant.
            if self.chargement is None or numero < self._recu:
                return
            if c is not None and not self.est_charge(c.artist.id):
                return
        elif numero != self._charge:
            return  # un autre artiste a été demandé depuis
        if c is None:
            self.absent.emit(nom)
            return
        self._recu = numero
        self.chargement = c
        self.arrive.emit(c, relecture)
