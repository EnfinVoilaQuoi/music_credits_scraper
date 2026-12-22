"""Le côté RUN du gestionnaire : un `src.cli` lancé par le superviseur parle à
`taches.db`.

Le superviseur pose dans l'environnement de l'enfant :
- `TACHE_ID` : la tâche qu'il exécute ;
- `TACHES_DB` : le chemin de `taches.db` ;
- `TACHES_FIN_DE_RUN=differee` : sauter la fin de run (export des décisions,
  sauvegarde du brut, copie hors disque), que le superviseur fera UNE fois par
  lot par `python -m src.cli fin-de-run` (plan du 2026-12-18, P1).

Le run y publie sa progression (au plus une fois par `INTERVALLE_S`) et y lit
sa demande d'arrêt (même cadence) : l'arrêt reste COOPÉRATIF, entre deux
morceaux, comme le Ctrl-C qu'il remplace. Une `taches.db` indisponible ne fait
jamais tomber le run : la progression se tait, l'arrêt se lit au tour suivant.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from src.taches.modele import Etat
from src.taches.stockage import Stockage, TacheInconnue

logger = logging.getLogger(__name__)

ENV_TACHE = "TACHE_ID"
ENV_BASE = "TACHES_DB"
ENV_FIN_DE_RUN = "TACHES_FIN_DE_RUN"
FIN_DIFFEREE = "differee"

#: Cadence des écritures de progression et des lectures d'arrêt.
INTERVALLE_S = 1.0


def fin_de_run_differee(environ: Mapping[str, str] = os.environ) -> bool:
    return environ.get(ENV_FIN_DE_RUN, "") == FIN_DIFFEREE


class LienTache:
    """Le lien d'un run avec sa tâche. `horloge` est injectable (tests)."""

    def __init__(
        self,
        stockage: Stockage,
        tache_id: int,
        horloge: Callable[[], float] = time.monotonic,
    ) -> None:
        self.stockage = stockage
        self.tache_id = tache_id
        self._horloge = horloge
        self._derniere_ecriture = float("-inf")
        self._derniere_lecture = float("-inf")
        self._arret = False
        self._en_panne = False

    def _panne(self, e: SQLAlchemyError) -> None:
        if not self._en_panne:
            logger.warning(f"taches.db indisponible ({type(e).__name__}) : progression muette")
        self._en_panne = True

    def progress(self, courant: int, total: int, libelle: str, etape: str = "") -> None:
        """Signature de `Hooks.progress`. La dernière valeur d'une rafale est
        perdue si elle tombe dans l'intervalle : la suivante la remplace."""
        maintenant = self._horloge()
        if maintenant - self._derniere_ecriture < INTERVALLE_S:
            return
        self._derniere_ecriture = maintenant
        try:
            self.stockage.noter_progression(
                self.tache_id, courant, total, libelle or "", etape or ""
            )
            self._en_panne = False
        except SQLAlchemyError as e:
            self._panne(e)

    def arret_demande(self) -> bool:
        """Vrai dès que le superviseur a demandé l'arrêt (reste vrai ensuite)."""
        if self._arret:
            return True
        maintenant = self._horloge()
        if maintenant - self._derniere_lecture < INTERVALLE_S:
            return False
        self._derniere_lecture = maintenant
        try:
            self._arret = self.stockage.etat(self.tache_id) == Etat.ARRET_DEMANDE
        except SQLAlchemyError as e:
            self._panne(e)
        return self._arret


def depuis_l_environnement(environ: Mapping[str, str] = os.environ) -> LienTache | None:
    """Le lien de ce processus, s'il a été lancé par le superviseur."""
    tache = environ.get(ENV_TACHE, "")
    base = environ.get(ENV_BASE, "")
    if not tache or not base:
        return None
    try:
        tache_id = int(tache)
    except ValueError:
        logger.warning(f"{ENV_TACHE}={tache!r} illisible : run sans lien avec sa tâche")
        return None
    stockage = Stockage(Path(base))
    try:
        stockage.fenetre_heritee = stockage.tache(tache_id).fenetre
    except TacheInconnue:
        logger.warning(f"Tâche {tache_id} absente de {base}")
    return LienTache(stockage, tache_id)
