"""Lit le détail Genius (relations, album, vidéo) des seules fiches demandées.

    python scripts/lire_details_genius.py --fiches 4146,4147          # à blanc : la liste
    python scripts/lire_details_genius.py --fiches 4146,4147 --apply  # backup, lecture, écriture

La liste de publications compte « Relations » manquante tant que la page n'a jamais
été lue (`genius_detail_checked_at` vide). Seul `disco` lisait ce détail, sur
l'artiste ENTIER ; ici, une requête `GET /songs/{id}` par fiche, celle de `disco`
(`GeniusAPI.apply_song_metadata`). Une page déjà lue est passée,
sauf `--relire` (une date Genius que la page gardée dément).
"""

import argparse
import sys
import time

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from sqlalchemy import bindparam, text

from src.api.genius_api import GeniusAPI
from src.config import DELAY_BETWEEN_REQUESTS
from src.utils.data_manager import DataManager
from src.utils.database_backup import get_backup_manager


def fiches_a_lire(dm: DataManager, ids: list[int], relire: bool = False) -> dict[int, list[int]]:
    """`{artiste: [fiches]}` des fiches demandées dont la page n'a jamais été lue
    (`relire` : lue ou non)."""
    requete = text(
        "SELECT artist_id, id FROM tracks WHERE id IN :ids AND genius_id IS NOT NULL "
        + ("" if relire else "AND genius_detail_checked_at IS NULL ")
        + "ORDER BY artist_id, id"
    ).bindparams(bindparam("ids", expanding=True))
    par_artiste: dict[int, list[int]] = {}
    with dm.engine.connect() as conn:
        for artiste, fiche in conn.execute(requete, {"ids": ids}):
            par_artiste.setdefault(artiste, []).append(fiche)
    return par_artiste


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fiches", required=True, help="ID de base séparés par des virgules")
    ap.add_argument("--relire", action="store_true", help="aussi les pages déjà lues")
    ap.add_argument("--apply", action="store_true", help="lit et écrit (backup d'abord)")
    args = ap.parse_args()

    dm = DataManager()
    ids = [int(i) for i in args.fiches.split(",") if i.strip()]
    par_artiste = fiches_a_lire(dm, ids, args.relire)
    total = sum(map(len, par_artiste.values()))
    print(f"{total} page(s) à lire sur {len(ids)} fiche(s) demandée(s).")
    if not args.apply or not total:
        return 0

    print(f"💾 Backup : {get_backup_manager().create_backup('before_details_genius')}")
    api, lues = GeniusAPI(), 0
    for artiste, fiches in par_artiste.items():
        voulues = set(fiches)
        for track in dm.get_artist_tracks(artiste):
            if track.id not in voulues:
                continue
            api.apply_song_metadata(track)
            if track.genius_detail_checked_at:
                dm.save_track(track)
                lues += 1
            else:
                print(f"⚠ sans réponse : {track.id} {track.title}")
            time.sleep(DELAY_BETWEEN_REQUESTS)
    print(f"✅ {lues} / {total} page(s) lue(s).")
    return 0 if lues == total else 2


if __name__ == "__main__":
    sys.exit(main())
