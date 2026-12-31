"""Une page Genius relue remet aussi la fiche d'accord avec la dernière réponse GARDÉE
de l'API : la page web ne dit ni les samples, ni ce que l'API ne confirme plus.

Sans réseau. Sans elle, un producteur que Genius a ôté survivait à la relecture, porté
par la réponse d'avant, et les samples restaient ceux de la première lecture (mesure du
2026-12-29 : 141 crédits et 123 fiches).
"""

from __future__ import annotations

from contextlib import closing

from src.api.genius_api import GeniusAPI
from src.models import Track
from src.persistence.brut import DonneesAbsentes
from src.utils.credits_genius_api import poser
from src.utils.logger import get_logger
from src.utils.pages_gardees import PagesGardees
from src.utils.samples_materialisation import TYPES_SAMPLE, rels_en_samples
from src.utils.track_soeurs import relations_de_la_page

logger = get_logger(__name__)


def rafraichir(tracks: list[Track]) -> int:
    """Rend le nombre de fiches changées ; l'appelant les sauve."""
    try:
        pages = PagesGardees()
    except DonneesAbsentes:
        return 0
    changees = 0
    with closing(pages):
        for t in tracks:
            song = pages.chanson_genius(t.genius_id) if t.genius_id else None
            if song is None:
                continue
            change = poser(t, song)
            lues = (
                GeniusAPI._extract_relationships(song) if song.get("song_relationships") else None
            )
            if lues is not None:
                # Flip 2b : samples/interpolations → track_samples (genius), le
                # reste (reprise, remix…) reste dans relationships.
                t._samples_pending = rels_en_samples(lues)
                if t._samples_pending:
                    change = True
                lues = [r for r in lues if r.get("type") not in TYPES_SAMPLE]
            relations = relations_de_la_page(t.relationships, lues)
            if relations is not None:
                t.relationships = relations
                t._relationships_pending = True
                change = True
            changees += change
    if changees:
        logger.info(f"Genius : {changees} fiche(s) remise(s) d'accord avec l'API gardée")
    return changees
