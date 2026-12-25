"""Le numéro d'une piste que son disque connaît et que la fiche n'a pas.

La place se pose quand la discographie lit la liste Deezer du disque. Une fiche dont
l'identifiant Deezer n'est venu qu'APRÈS cette lecture restait sans numéro pour de bon :
le disque est connu, aucun run ne relit sa liste (155 pistes le 2026-12-26, « Desiigner »
sur *LMF*, « Mannschaft » sur *JVLIVS II*). La liste est gardée dans le brut : la place
s'y relit sans réseau, en fin de run.
"""

from __future__ import annotations

import collections
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.utils.appartenance_disque import CatalogueDuBrut
from src.utils.logger import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class Place:
    lien_id: int
    track_id: int
    titre: str
    parution: str
    disque: int
    numero: int


def _place_dans_la_liste(liste: list[dict], deezer_id, isrc) -> tuple[int, int] | None:
    """PUR. Par l'ID Deezer, sinon par l'ISRC : jamais par le titre (« Outro »)."""
    siennes = [p for p in liste if deezer_id and p["id"] == str(deezer_id)]
    if not siennes and isrc:
        siennes = [p for p in liste if (p["isrc"] or "").upper() == str(isrc).upper()]
    places = {(p["disque"] or 1, p["numero"]) for p in siennes if p["numero"]}
    return places.pop() if len(places) == 1 else None


def pistes_a_numeroter(
    conn, chemin_brut: Path | str | None, artist_ids: Iterable[int] | None = None
) -> list[Place]:
    """Les liens sans numéro dont la liste Deezer du disque donne la place, LIBRE."""
    sql = (
        "SELECT rt.id, rt.release_id, rt.track_id, r.title AS parution, r.deezer_album_id, "
        "t.title, t.deezer_id, t.isrc FROM release_tracks rt "
        "JOIN releases r ON r.id = rt.release_id JOIN tracks t ON t.id = rt.track_id "
        "WHERE rt.track_number IS NULL AND r.deezer_album_id IS NOT NULL "
        "AND (t.deezer_id IS NOT NULL OR t.isrc IS NOT NULL)"
    )
    if artist_ids is not None:
        voulus = ",".join(str(int(a)) for a in sorted(set(artist_ids))) or "NULL"
        sql += f" AND r.artist_id IN ({voulus})"
    liens = conn.execute(text(sql + " ORDER BY rt.id")).all()
    if not liens:
        return []
    cat = CatalogueDuBrut(chemin_brut, albums={lien.deezer_album_id for lien in liens})
    prises = collections.defaultdict(set)
    for rid, disque, numero in conn.execute(
        text(
            "SELECT release_id, disc_number, track_number FROM release_tracks "
            "WHERE track_number IS NOT NULL"
        )
    ):
        prises[rid].add((disque or 1, numero))
    trouvees: dict[tuple, list[Place]] = collections.defaultdict(list)
    for lien in liens:
        liste = cat.albums.get(str(lien.deezer_album_id)) or []
        place = _place_dans_la_liste(liste, lien.deezer_id, lien.isrc)
        if place is not None and place not in prises[lien.release_id]:
            trouvees[(lien.release_id, place)].append(
                Place(lien.id, lien.track_id, lien.title, lien.parution, *place)
            )
    # Deux fiches pour une même place : l'une est un doublon, au panneau de le dire.
    return [places[0] for places in trouvees.values() if len(places) == 1]


def numeroter(engine, artist_ids: Iterable[int] | None = None) -> int:
    """Pose les numéros retrouvés ; rend leur nombre. Ne lève pas : fin de run."""
    from src.persistence import brut

    try:
        with engine.connect() as conn:
            places = pistes_a_numeroter(conn, brut.chemin_lu(), artist_ids)
        if places:
            with engine.begin() as conn:
                for p in places:
                    conn.execute(
                        text(
                            "UPDATE release_tracks SET disc_number = :d, track_number = :n, "
                            "position_source = 'deezer', updated_at = :q "
                            "WHERE id = :i AND track_number IS NULL"
                        ),
                        {"d": p.disque, "n": p.numero, "q": datetime.now(), "i": p.lien_id},
                    )
    except (SQLAlchemyError, OSError, brut.DonneesAbsentes):
        logger.exception("Numéros de piste non relus")
        return 0
    if places:
        logger.info(f"🔢 {len(places)} piste(s) numérotée(s) par la liste Deezer gardée")
    return len(places)
