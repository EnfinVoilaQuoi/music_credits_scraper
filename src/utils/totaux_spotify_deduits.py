"""Le total Spotify d'un disque, déduit de ses fiches quand le total lu est impossible.

Un disque ne fait pas moins que l'une de ses pistes. Kworb ne compte que les parutions
qu'il suit (*Curtain Call: The Hits*, 883 M contre 3,3 milliards pour « Without Me »), et
l'album Spotify relié peut être incomplet (« Ms. Jackson / Sole Sunday », 41 M contre
1,77 milliard) : 57 disques le 2026-12-26. Le total devient alors la SOMME des compteurs
distincts de ses fiches (décision utilisateur 2026-12-26) ; un best-of compte toutes les
écoutes de ses titres, comme les totaux lus chez Spotify.

La source `fiches` le dit : ce total suit ensuite ses fiches à chaque fin de run, jusqu'à
ce qu'une lecture vraisemblable du lecteur web le remplace. Un total partiel mais
AU-DESSUS de sa meilleure piste (91 disques ce jour-là) n'est pas touché : rien ne prouve
qu'il est faux.
"""

from __future__ import annotations

import collections
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.utils.compteurs_partages import compteurs_sans_doublon
from src.utils.logger import get_logger
from src.utils.projets_en_base import poser_streams_spotify
from src.utils.totaux_albums_spotify import SOURCE_FICHES

logger = get_logger(__name__)

#: Un total de disque sous une seule de ses pistes : lus à deux dates, les compteurs
#: s'écartent un peu sans que rien soit faux.
MARGE_DU_TOTAL = 1.1


@dataclass(frozen=True)
class Deduit:
    artist_id: int
    projet_id: int
    titre: str
    en_base: int
    source: str | None
    total: int
    #: La plus récente lecture des fiches : la date du total.
    lu_le: str | None


def total_deduit(en_base: int, source: str | None, compteurs: list[int]) -> int | None:
    """PUR. Le total à écrire d'après les compteurs des fiches du disque ; None : celui
    en base reste."""
    if not compteurs:
        return None
    if source != SOURCE_FICHES and max(compteurs) <= MARGE_DU_TOTAL * en_base:
        return None
    total = sum(compteurs_sans_doublon(compteurs))
    return total if total != en_base else None


def totaux_a_deduire(conn, artist_ids: Iterable[int] | None = None) -> list[Deduit]:
    """Les disques dont le total est à déduire, ou déduit et dépassé (toute la base par
    défaut)."""
    voulus = set(artist_ids) if artist_ids is not None else None
    fiches: dict[int, dict[int, tuple[int, str]]] = collections.defaultdict(dict)
    # Ses disques seulement : sur celui d'un tiers, les fiches ne sont qu'une part.
    for pid, tid, n, lu in conn.execute(
        text(
            "SELECT r.projet_id, t.id, t.spotify_streams, t.spotify_streams_updated "
            "FROM releases r JOIN release_tracks rt ON rt.release_id = r.id "
            "JOIN tracks t ON t.id = rt.track_id "
            "WHERE r.projet_id > 0 AND r.scope = 'own' AND t.spotify_streams > 0"
        )
    ):
        fiches[pid][tid] = (n, str(lu or ""))
    deduits = []
    for r in conn.execute(
        text(
            "SELECT id, artist_id, titre, spotify_streams, spotify_streams_source "
            "FROM projets WHERE spotify_streams > 0 ORDER BY id"
        )
    ):
        if voulus is not None and r.artist_id not in voulus:
            continue
        siennes = list(fiches.get(r.id, {}).values())
        total = total_deduit(r.spotify_streams, r.spotify_streams_source, [n for n, _ in siennes])
        if total is not None:
            lu_le = max(lu for _, lu in siennes) or None
            deduits.append(
                Deduit(
                    r.artist_id,
                    r.id,
                    r.titre,
                    r.spotify_streams,
                    r.spotify_streams_source,
                    total,
                    lu_le,
                )
            )
    return deduits


def remettre_a_jour(engine, artist_ids: Iterable[int] | None = None) -> int:
    """Écrit les totaux déduits (toute la base par défaut) ; rend leur nombre. Ne lève pas : l'audit dit ce qui
    reste (`total_sous_une_piste`)."""
    try:
        with engine.connect() as conn:
            deduits = totaux_a_deduire(conn, artist_ids)
        if deduits:
            with engine.begin() as conn:
                for d in deduits:
                    poser_streams_spotify(
                        conn,
                        d.projet_id,
                        streams=d.total,
                        daily_streams=None,
                        spotify_album_ids=None,
                        updated_at=d.lu_le or str(datetime.now()),
                        source=SOURCE_FICHES,
                    )
    except SQLAlchemyError:
        logger.exception("Totaux Spotify des disques non déduits de leurs fiches")
        return 0
    if deduits:
        logger.info(f"💿 {len(deduits)} total(aux) Spotify de disque déduit(s) de ses fiches")
    return len(deduits)
