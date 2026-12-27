"""Rattrapage : les dates de parution que Genius ou Deezer démentent.

    python scripts/corriger_dates_parutions.py                  # à blanc (défaut)
    python scripts/corriger_dates_parutions.py --base copie.db  # à blanc sur une copie
    python scripts/corriger_dates_parutions.py --apply          # backup + écriture

Trois juges de `utils.dates_parutions` : `date_d_album` (la parution porte la
date d'une de ses pistes, 2026-12-22), `date_confirmee` (une date d'album que les
pistes confirment, rééditions comprises, 2026-12-27) et `date_juste` (une année que Genius ET
Deezer démentent). Les témoins sont lus hors ligne dans le brut.
"""

import argparse
import sqlite3
import sys
from contextlib import closing

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from src.persistence import brut
from src.services.dates_d_album import date_genius, dates_dementies, lire_au_brut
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


def corrections(chemin_base, chemin_brut) -> list[tuple[int, str, str, str, str]]:
    """`(parution, artiste, titre, date en base, date juste)`."""
    trouvees = []
    with (
        closing(sqlite3.connect(f"file:{chemin_base}?mode=ro", uri=True)) as base,
        closing(sqlite3.connect(f"file:{chemin_brut}?mode=ro", uri=True)) as lu,
    ):
        for rid, artiste, titre, date, album, genius, fiches in base.execute(_PARUTIONS):
            deezer = lire_au_brut(lu, "deezer", f"https://api.deezer.com/album/{album}")
            juste = date_juste(date, date_genius(lu, genius), deezer.get("release_date"), fiches)
            if juste:
                trouvees.append((rid, artiste, titre, date, juste))
        noms = dict(base.execute("SELECT id, name FROM artists"))
        vues = {t[0] for t in trouvees}
        trouvees += [
            (d.release_id, noms[d.artist_id], d.titre, d.date, d.juste)
            for d in dates_dementies(base, chemin_brut)
            if d.release_id not in vues
        ]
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
    print(f"{len(trouvees)} date(s) de parution démenties")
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
