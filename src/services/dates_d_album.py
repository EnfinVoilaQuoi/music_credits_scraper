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
from src.utils.dates_parutions import date_d_album

_PARUTIONS = """
SELECT r.id, r.artist_id, r.title, substr(r.release_date, 1, 10), r.deezer_album_id,
       (SELECT group_concat(i.external_id) FROM release_identifiers i
        WHERE i.release_id = r.id AND i.source = 'genius')
FROM releases r
WHERE r.status = 'confirmed' AND r.release_date IS NOT NULL
  AND EXISTS (SELECT 1 FROM release_tracks x JOIN tracks t ON t.id = x.track_id
              WHERE x.release_id = r.id
                AND substr(t.release_date, 1, 10) = substr(r.release_date, 1, 10))
ORDER BY r.id
"""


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
    trouvees = []
    with closing(sqlite3.connect(f"file:{Path(chemin).as_posix()}?mode=ro", uri=True)) as lu:
        for rid, artiste, titre, jour, album, genius in base.execute(_PARUTIONS).fetchall():
            if artistes is not None and artiste not in artistes:
                continue
            g = date_genius(lu, genius)
            d = (
                lire_au_brut(lu, "deezer", f"https://api.deezer.com/album/{album}").get(
                    "release_date"
                )
                if album
                else None
            )
            d = None if not d or d.startswith("0000") else d
            juste = date_d_album(jour, g, d, fiches[rid])
            if juste:
                trouvees.append(DateDementie(rid, artiste, titre, jour, g, d, juste))
    return trouvees
