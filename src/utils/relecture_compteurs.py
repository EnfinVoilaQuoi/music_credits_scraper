"""Relire UN compteur Spotify avant de juger un écart avec Kworb.

Kworb passe avant la passe Spotify : une ligne écartée (« un autre upload »)
l'était sur la foi d'une lecture parfois vieille de semaines. « Back Like That
(Remix) » : ligne Kworb à 10,0 M, 24,2 M lus en novembre 2026, quand Spotify
additionnait encore le remix et l'original (2026-12-22).
"""

from __future__ import annotations

from src.concurrency import async_loop
from src.observability.issues import SansReponse
from src.utils.logger import get_logger

logger = get_logger(__name__)


def relire_compteur(spotify_id: str) -> int | None:
    """Le compteur actuel d'un ID, par les requêtes du lecteur web. None : pas de
    réponse, ou pas de compteur affiché — on garde alors l'ancienne lecture."""
    from src.api.spotify_pathfinder import SpotifyPathfinder

    async def _lire():
        async with SpotifyPathfinder() as sp:
            return await sp.piste(spotify_id)

    try:
        piste = async_loop.run_sync(_lire())
    except SansReponse as e:
        logger.info(f"Compteur Spotify {spotify_id} non relu : {e}")
        return None
    return piste.compteur if piste is not None else None
