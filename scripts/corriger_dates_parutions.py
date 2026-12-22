"""Rattrapage : les dates de parution que Genius ET Deezer démentent.

    python scripts/corriger_dates_parutions.py                  # à blanc (défaut)
    python scripts/corriger_dates_parutions.py --base copie.db  # à blanc sur une copie
    python scripts/corriger_dates_parutions.py --apply          # backup + écriture

Juge : `utils.dates_parutions.date_juste`. Les deux témoins sont lus hors ligne
dans le brut (`/albums/{id}` de Genius, `/album/{id}` de Deezer).
"""

import argparse
import json
import sqlite3
import sys
import zlib
from contextlib import closing

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from src.persistence import brut
from src.utils.dates_parutions import date_juste

_PARUTIONS = """
SELECT r.id, a.name, r.title, substr(r.release_date, 1, 10), r.deezer_album_id,
       (SELECT group_concat(i.external_id) FROM release_identifiers i
        WHERE i.release_id = r.id AND i.source = 'genius'),
       substr(min(t.release_date), 1, 10)
FROM releases r
JOIN artists a ON a.id = r.artist_id
JOIN release_tracks x ON x.release_id = r.id
JOIN tracks t ON t.id = x.track_id
WHERE r.release_date IS NOT NULL AND t.release_date IS NOT NULL AND r.deezer_album_id IS NOT NULL
GROUP BY r.id
HAVING substr(min(t.release_date), 1, 4) > substr(r.release_date, 1, 4)
ORDER BY a.name, r.title
"""


def _lire(conn, source: str, url: str) -> dict:
    ligne = conn.execute(
        "SELECT corps FROM brut WHERE source = ? AND requete = ? "
        "ORDER BY derniere_lecture DESC LIMIT 1",
        (source, url),
    ).fetchone()
    try:
        return json.loads(zlib.decompress(ligne[0])) if ligne else {}
    except (zlib.error, ValueError):
        return {}


def _date_genius(conn, ids: str | None) -> str | None:
    dates = []
    for album_id in (ids or "").split(","):
        reponse = _lire(conn, "genius_api", f"https://api.genius.com/albums/{album_id}")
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


def corrections(chemin_base, chemin_brut) -> list[tuple[int, str, str, str, str]]:
    """`(parution, artiste, titre, date en base, date juste)`."""
    trouvees = []
    with (
        closing(sqlite3.connect(f"file:{chemin_base}?mode=ro", uri=True)) as base,
        closing(sqlite3.connect(f"file:{chemin_brut}?mode=ro", uri=True)) as lu,
    ):
        for rid, artiste, titre, date, album, genius, fiches in base.execute(_PARUTIONS):
            deezer = _lire(lu, "deezer", f"https://api.deezer.com/album/{album}")
            juste = date_juste(date, _date_genius(lu, genius), deezer.get("release_date"), fiches)
            if juste:
                trouvees.append((rid, artiste, titre, date, juste))
    return trouvees


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="backup puis écriture")
    parser.add_argument("--base", help="une copie de la base (à blanc seulement)")
    args = parser.parse_args(argv)
    if args.apply and args.base:
        parser.error("--apply écrit dans la vraie base : sans --base")

    from src.utils.data_manager import DataManager

    dm = None if args.base else DataManager()
    trouvees = corrections(args.base or dm.db_path, brut.chemin_lu())
    for rid, artiste, titre, date, juste in trouvees:
        print(f"   #{rid} {artiste} — {titre} : {date} → {juste}")
    print(f"{len(trouvees)} date(s) de parution démenties par Genius et Deezer")
    if not args.apply:
        print("À blanc : rien n'est écrit (--apply pour appliquer).")
        return 0

    from src.utils.database_backup import get_backup_manager

    if not get_backup_manager().create_backup("before_dates_parutions"):
        print("❌ Sauvegarde impossible : rien n'est écrit.")
        return 1
    print(
        f"✅ {dm.corriger_dates_de_parutions({t[0]: t[4] for t in trouvees})} date(s) corrigée(s)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
