"""Le numéro d'une piste que son disque connaît et que la fiche n'a pas.

Deux magasins : le LIEN fiche → parution (disque, numéro) et la colonne de la fiche,
`tracks.track_number`, que lisent le studio et CustomTkinter. La colonne se DÉDUIT du
lien (`fiches_a_numeroter`) : 22 000 étaient vides, d'autres gardaient le « 1 » du single
paru avant l'album (2026-12-26).

La place du lien se pose quand la discographie lit la liste Deezer du disque. Une fiche dont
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
from src.utils.title_matching import cle_album
from src.utils.version_descriptors import meme_socle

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


def pistes_mal_numerotees(
    conn, chemin_brut: Path | str | None, artist_ids: Iterable[int] | None = None
) -> list[tuple[Place, int, int]]:
    """`[(place selon la liste Deezer, disque en base, numéro en base)]` des liens dont le
    numéro, POSÉ depuis Deezer, n'est pas celui de la liste gardée. Un single range souvent
    deux fois le morceau (« Clean », explicite) : l'une ou l'autre place est la sienne."""
    limite = ""
    if artist_ids is not None:
        voulus = ",".join(str(int(a)) for a in sorted(set(artist_ids))) or "NULL"
        limite = f"AND r.artist_id IN ({voulus}) "
    liens = conn.execute(
        text(
            "SELECT rt.id, rt.track_id, r.title AS parution, r.deezer_album_id, t.title, "
            "t.deezer_id, t.isrc, COALESCE(rt.disc_number, 1) AS disque, rt.track_number AS numero "
            "FROM release_tracks rt JOIN releases r ON r.id = rt.release_id "
            "JOIN tracks t ON t.id = rt.track_id WHERE rt.track_number IS NOT NULL "
            "AND rt.position_source = 'deezer' AND r.deezer_album_id IS NOT NULL "
            f"{limite}ORDER BY rt.id"
        )
    ).all()
    if not liens:
        return []
    cat = CatalogueDuBrut(chemin_brut, albums={lien.deezer_album_id for lien in liens})
    fausses = []
    for lien in liens:
        liste = cat.albums.get(str(lien.deezer_album_id)) or []
        place = _place_dans_la_liste(liste, lien.deezer_id, lien.isrc)
        titres = {(p["disque"] or 1, p["numero"]): p["title"] for p in liste}
        ici = titres.get((lien.disque, lien.numero))
        if place and place != (lien.disque, lien.numero) and not meme_socle(ici, titres[place]):
            juste = Place(lien.id, lien.track_id, lien.title, lien.parution, *place)
            fausses.append((juste, lien.disque, lien.numero))
    return fausses


def _debuts_de_disque(places: Iterable[tuple[int, int]]) -> dict[int, int]:
    """PUR. Ce qui précède chaque disque : le deuxième CD d'un album de 20 pistes
    commence à 21, comme Genius les numérote."""
    derniers: dict[int, int] = collections.defaultdict(int)
    for disque, numero in places:
        derniers[disque] = max(derniers[disque], numero)
    return {d: sum(n for e, n in derniers.items() if e < d) for d in derniers}


def fiches_a_numeroter(conn, chemin_brut: Path | str | None) -> list[tuple[int, int]]:
    """`[(fiche, numéro)]` là où la colonne n'est pas la place de la fiche sur SON album
    (le titre de la parution est celui de l'album). Plusieurs éditions : celle qui place
    le plus de fiches, pour que tout l'album suive le même ordre."""
    liens = collections.defaultdict(list)
    for r in conn.execute(
        text(
            "SELECT rt.release_id, r.title, r.deezer_album_id, COALESCE(rt.disc_number, 1) AS "
            "disque, rt.track_number AS numero, t.id, t.album, t.track_number AS colonne "
            "FROM release_tracks rt JOIN releases r ON r.id = rt.release_id "
            "JOIN tracks t ON t.id = rt.track_id AND t.artist_id = r.artist_id "
            "WHERE rt.track_number IS NOT NULL AND t.album IS NOT NULL ORDER BY rt.release_id"
        )
    ):
        liens[r.release_id].append(r)
    multiples = {
        str(ls[0].deezer_album_id)
        for ls in liens.values()
        if ls[0].deezer_album_id and any(x.disque > 1 for x in ls)
    }
    listes = CatalogueDuBrut(chemin_brut, albums=multiples).albums if multiples else {}
    choisies: dict[int, tuple[int, int, int | None]] = {}
    for ls in sorted(liens.values(), key=len, reverse=True):
        # La liste entière si on l'a : la dernière piste d'un CD peut manquer en base.
        liste = listes.get(str(ls[0].deezer_album_id)) or []
        places = [(p["disque"] or 1, p["numero"]) for p in liste if p["numero"]]
        debuts = _debuts_de_disque(places + [(x.disque, x.numero) for x in ls])
        cle = cle_album(ls[0].title)
        for x in ls:
            if x.id not in choisies and cle_album(x.album) == cle:
                choisies[x.id] = (x.id, debuts[x.disque] + x.numero, x.colonne)
    return sorted((i, n) for i, n, colonne in choisies.values() if n != colonne)


def numeroter(engine, artist_ids: Iterable[int] | None = None) -> int:
    """Pose les numéros retrouvés, sur les liens puis sur les fiches ; rend leur nombre.
    Ne lève pas : fin de run."""
    from src.persistence import brut

    try:
        with engine.connect() as conn:
            chemin = brut.chemin_lu()
            places = pistes_a_numeroter(conn, chemin, artist_ids)
            fausses = [p for p, _, _ in pistes_mal_numerotees(conn, chemin, artist_ids)]
        if fausses:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE release_tracks SET disc_number = :d, track_number = :n, "
                        "updated_at = :q WHERE id = :i"
                    ),
                    [
                        {"d": p.disque, "n": p.numero, "q": datetime.now(), "i": p.lien_id}
                        for p in fausses
                    ],
                )
            logger.info(f"🔢 {len(fausses)} piste(s) remise(s) à leur place selon Deezer")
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
        with engine.connect() as conn:
            fiches = fiches_a_numeroter(conn, chemin)
        if fiches:
            with engine.begin() as conn:
                conn.execute(
                    text("UPDATE tracks SET track_number = :n WHERE id = :i"),
                    [{"n": n, "i": i} for i, n in fiches],
                )
    except (SQLAlchemyError, OSError, brut.DonneesAbsentes):
        logger.exception("Numéros de piste non relus")
        return 0
    if places:
        logger.info(f"🔢 {len(places)} piste(s) numérotée(s) par la liste Deezer gardée")
    if fiches:
        logger.info(f"🔢 {len(fiches)} fiche(s) au numéro de leur disque")
    return len(places) + len(fausses) + len(fiches)
