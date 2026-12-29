"""Les fiches prennent le titre que leur page Genius porte aujourd'hui.

Le juge est `utils.titre_de_la_page.titre_a_suivre` ; ici, la lecture HORS LIGNE de la
dernière page gardée (`utils.pages_gardees`) et l'écriture. Un titre saisi à la main
(`corrections_fiches.titre_accepte`) ne bouge jamais."""

from __future__ import annotations

from contextlib import closing

from src.persistence.brut import DonneesAbsentes
from src.utils import corrections_fiches as cf
from src.utils.logger import get_logger
from src.utils.pages_gardees import PagesGardees
from src.utils.titre_de_la_page import titre_a_suivre
from src.utils.version_descriptors import meme_titre_normalise

logger = get_logger(__name__)


def titres_a_suivre(tracks, pages: PagesGardees) -> list[tuple[object, str]]:
    """`[(fiche, titre de sa page)]`. Deezer et Spotify ne sont lus que sur un écart."""
    trouves = []
    for t in tracks:
        page = pages.genius(t.genius_id) if t.genius_id else None
        if page is None or meme_titre_normalise(t.title, page.titre):
            continue
        lues = (
            pages.deezer(t.deezer_id) if t.deezer_id else None,
            pages.spotify(t.spotify_id) if t.spotify_id else None,
        )
        neuf = titre_a_suivre(t.title, page.titre, [p.titre for p in lues if p])
        if neuf and not cf.titre_accepte(t):
            trouves.append((t, neuf))
    return trouves


def suivre_les_titres(dm, tracks, *, appliquer: bool = True) -> list[tuple[int, str, str]]:
    """Renomme les fiches dont la page a changé de titre : `[(fiche, ancien, nouveau)]`.
    Un titre déjà pris par une autre fiche de l'artiste est laissé, et dit."""
    try:
        pages = PagesGardees()
    except DonneesAbsentes:
        return []
    with closing(pages):
        trouves = titres_a_suivre(tracks, pages)
    faits = []
    for t, neuf in trouves:
        if appliquer and not dm.rename_track(t.id, neuf, homonyme_genius=True):
            continue
        faits.append((t.id, t.title, neuf))
        if appliquer:
            logger.info(f"🏷️ Titre de la page Genius : #{t.id} « {t.title} » → « {neuf} »")
            t.title = neuf
    return faits
