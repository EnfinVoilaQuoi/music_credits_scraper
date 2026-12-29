"""Les parutions qui portent la date d'une de leurs PISTES au lieu de la leur.

Le juge est `utils.dates_parutions.date_d_album` ; ici, la lecture HORS LIGNE de
ses témoins dans le brut (`/albums/{id}` de Genius, `/album/{id}` de Deezer).
Partagé par l'audit (`date_d_album`) et `scripts/corriger_dates_parutions.py`."""

from __future__ import annotations

import json
import sqlite3
import zlib
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from src.persistence import brut
from src.utils.dates_parutions import date_confirmee, date_d_album, date_portee_par_genius

_PARUTIONS = """
SELECT id, artist_id, title, substr(release_date, 1, 10), deezer_album_id, scope FROM releases
WHERE status = 'confirmed' AND release_date IS NOT NULL ORDER BY id
"""


#: Sources d'une date de piste qui ne sont pas une mise en ligne.
SOURCES_HORS_PLATEFORME = ("genius", "manual", "discogs", "musicbrainz")


@dataclass(frozen=True)
class DateDementie:
    release_id: int
    artist_id: int
    titre: str
    date: str
    genius: str | None
    deezer: str | None
    juste: str


def lire_au_brut(conn, source: str, url: str) -> dict:
    """La dernière réponse gardée de cette requête, `{}` sans elle."""
    ligne = conn.execute(
        "SELECT corps FROM brut WHERE source = ? AND requete = ? "
        "ORDER BY derniere_lecture DESC LIMIT 1",
        (source, url),
    ).fetchone()
    try:
        return json.loads(zlib.decompress(ligne[0])) if ligne else {}
    except (zlib.error, ValueError):
        return {}


def date_genius(conn, ids: str | None) -> str | None:
    """La date des albums Genius `ids` (« 12,34 »), à sa précision ; la plus ancienne."""
    dates = []
    for album_id in filter(None, (ids or "").split(",")):
        reponse = lire_au_brut(conn, "genius_api", f"https://api.genius.com/albums/{album_id}")
        album = (reponse.get("response") or {}).get("album") or {}
        c = album.get("release_date_components") or {}
        if c.get("year"):
            morceaux = [f"{c['year']:04d}"]
            for cle in ("month", "day"):
                if not c.get(cle):
                    break
                morceaux.append(f"{c[cle]:02d}")
            dates.append("-".join(morceaux))
    return min(dates, default=None)


def _ajouts_des_reeditions(base: sqlite3.Connection) -> dict[int, list[str]]:
    """`{parution: dates des titres qu'elle ajoute à l'original}` : l'original est la
    plus ancienne édition du projet, la plus courte à date égale."""
    projets: dict[int, dict[int, tuple[str, dict[int, str | None]]]] = defaultdict(dict)
    for projet, rid, jour, tid, sortie in base.execute(
        "SELECT r.projet_id, r.id, substr(r.release_date, 1, 10), t.id, "
        "substr(t.release_date, 1, 10) FROM releases r "
        "JOIN release_tracks x ON x.release_id = r.id JOIN tracks t ON t.id = x.track_id "
        "WHERE r.projet_id IS NOT NULL AND r.scope = 'own' AND r.status = 'confirmed' "
        "AND r.release_date IS NOT NULL"
    ):
        projets[projet].setdefault(rid, (jour, {}))[1][tid] = sortie
    ajouts = {}
    for editions in projets.values():
        original = min(editions, key=lambda r: (editions[r][0], len(editions[r][1]), r))
        for rid, (_jour, pistes) in editions.items():
            if rid != original:
                neuves = [d for t, d in pistes.items() if d and t not in editions[original][1]]
                ajouts[rid] = neuves
    return ajouts


def dates_dementies(
    base: sqlite3.Connection, chemin_brut: Path | None = None, artistes=None
) -> list[DateDementie]:
    """Les parutions à redater, base et brut en lecture seule. `artistes` : leurs
    seuls identifiants (tous par défaut)."""
    chemin = brut.chemin_lu(chemin_brut)
    if not Path(chemin).exists():
        return []
    fiches: dict[int, list[str]] = defaultdict(list)
    for rid, jour in base.execute(
        "SELECT x.release_id, substr(t.release_date, 1, 10) FROM release_tracks x "
        "JOIN tracks t ON t.id = x.track_id WHERE t.release_date IS NOT NULL"
    ):
        fiches[rid].append(jour)
    genius: dict[int, list[str]] = defaultdict(list)
    for rid, album_id in base.execute(
        "SELECT release_id, external_id FROM release_identifiers WHERE source = 'genius'"
    ):
        genius[rid].append(str(album_id))
    ajouts = _ajouts_des_reeditions(base)
    # Les dates de pistes qu'un autre que les plateformes donne : elles seules
    # confirment Deezer quand il date une mise en ligne tardive.
    hors_deezer: dict[int, list[str]] = defaultdict(list)
    for rid, jour, _fiche in base.execute(
        "SELECT DISTINCT x.release_id, substr(o.value, 1, 10), o.track_id FROM release_tracks x "
        "JOIN observations o ON o.track_id = x.track_id WHERE o.field = 'release_date' "
        f"AND o.source IN ({', '.join('?' * len(SOURCES_HORS_PLATEFORME))})",
        SOURCES_HORS_PLATEFORME,
    ):
        hors_deezer[rid].append(jour)
    trouvees = []
    with closing(sqlite3.connect(f"file:{Path(chemin).as_posix()}?mode=ro", uri=True)) as lu:
        for rid, artiste, titre, jour, album, scope in base.execute(_PARUTIONS).fetchall():
            if artistes is not None and artiste not in artistes:
                continue
            # Sur le disque d'un tiers, les fiches ne sont qu'une part des pistes.
            sien = scope == "own" and any(f > jour for f in fiches[rid])
            if jour not in fiches[rid] and not sien:
                continue
            g = date_genius(lu, ",".join(genius[rid]))
            d = (
                lire_au_brut(lu, "deezer", f"https://api.deezer.com/album/{album}").get(
                    "release_date"
                )
                if album
                else None
            )
            d = None if not d or d.startswith("0000") else d
            juste = date_d_album(jour, g, d, fiches[rid]) if jour in fiches[rid] else None
            if juste is None and sien:
                juste = date_confirmee(
                    jour, g, d, fiches[rid], ajouts.get(rid, ()), hors_deezer[rid]
                ) or date_portee_par_genius(jour, g, d, fiches[rid], hors_deezer[rid], titre)
            if juste:
                trouvees.append(DateDementie(rid, artiste, titre, jour, g, d, juste))
    return trouvees
