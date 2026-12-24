"""Les pistes des disques ANCIENS d'un canal YouTube Music, gardées d'un run à l'autre.

La liste entière d'un canal (E4, 2026-12-23) compte jusqu'à 177 disques (The Game),
une requête chacun ; un disque sorti ne change pas de pistes. Seuls les disques
au-delà de la page artiste passent par ce cache, relus au bout de
`ytm_disque_relecture_jours`. Les vues n'y sont pas : elles se redemandent à chaque
run, par les ID de vidéo.

Le titre seul n'y suffit pas (`piste_concorde`) : la suite d'un canal porte ses
lives, ses « Chopped & Screwed » et ses mixtapes, aux titres nus des morceaux
studio. Sur 1 572 vidéos neuves, 143 étaient à plus de 5 s de la fiche.
"""

from __future__ import annotations

import time

from src.config import CACHES_DIR, settings
from src.utils.fichiers_json import ecrire_atomique, lire_cache
from src.utils.logger import get_logger
from src.utils.seuils_durees import MEME_ENREGISTREMENT_S
from src.utils.version_descriptors import (
    disque_live,
    meme_disque,
    meme_disque_edition,
    porte_une_version,
)

logger = get_logger(__name__)

FICHIER = "ytm_disques.json"
#: Écart au-delà duquel deux durées ne sont plus celles d'un même enregistrement.
_ECART_MAX_S = MEME_ENREGISTREMENT_S


def _dit_une_version(titre: str | None) -> bool:
    return porte_une_version(titre) or disque_live(titre)


def disque_d_une_autre_version(disque: str, fiche) -> bool:
    """PUR. Un disque de version (live, remix, acoustique, instrumental) ne sert qu'une
    fiche qui en dit une, par son titre ou par son disque : *The Life Acoustic*
    d'Everlast comptait dans sept fiches studio. Une ÉDITION du disque de la fiche
    (« Take Care (Deluxe Version) ») n'est pas une version."""
    return _dit_une_version(disque) and not (
        porte_une_version(fiche.title)
        or _dit_une_version(fiche.album)
        or meme_disque_edition(disque, fiche.album)
    )


def piste_concorde(disque: str, duree: int | None, fiche) -> bool:
    """PUR. La piste au titre de la fiche, lue sur un disque de la suite, est bien
    son enregistrement. Dans le doute, non : la fiche garde ses voies d'avant (vidéos
    connues, recherche).

    · le disque n'est pas celui d'une autre version (`disque_d_une_autre_version`) ;
    · la durée doit être celle d'une source de la fiche ; sans durée à comparer, le
      disque doit être le sien."""
    if disque_d_une_autre_version(disque, fiche):
        return False
    connues = {d for d in (fiche.duration, *fiche.durations_observees.values()) if d}
    if not duree or not connues:
        return meme_disque(disque, fiche.album)
    return any(abs(duree - d) <= _ECART_MAX_S for d in connues)


class CacheDesDisques:
    """`{browseId: {"lu_le": epoch, "pistes": [[titre, videoId, durée], …]}}`."""

    def __init__(self, chemin=None):
        self.chemin = chemin or CACHES_DIR / FICHIER
        self._disques = lire_cache(self.chemin)
        self._change = False

    def pistes(self, browse_id: str) -> list[dict] | None:
        """Les pistes gardées, à la forme de `get_album_tracks_raw` ; None = à lire."""
        garde = self._disques.get(browse_id)
        if not garde or time.time() - garde["lu_le"] > settings.ytm_disque_relecture_jours * 86400:
            return None
        return [
            {"title": t, "video_id": v, "views_str": None, "duree": d}
            for t, v, d in garde["pistes"]
        ]

    def garder(self, browse_id: str, pistes: list[dict]) -> None:
        """Un disque sans piste, ou dont une piste n'a pas de vidéo, se relira."""
        if pistes and all(p.get("video_id") for p in pistes):
            self._disques[browse_id] = {
                "lu_le": time.time(),
                "pistes": [[p["title"], p["video_id"], p["duree"]] for p in pistes],
            }
            self._change = True

    def enregistrer(self) -> None:
        if not self._change:
            return
        try:
            ecrire_atomique(self.chemin, self._disques, indent=None)
            self._change = False
        except OSError as e:
            logger.error(f"Cache des disques YTM non écrit : {e}")
