"""Relie les fiches sans page Genius à la page qu'un autre artiste a déjà.

Rattrapage de la famille d'audit `soeur_non_reliee` : même ID de catalogue, même
titre, même durée (`services.soeurs_sans_page`). Le crédit de l'artiste se lit
au détail de la page (API Genius) ; non crédité, la fiche reste telle quelle.
Une fiche dont l'artiste porte DÉJÀ la page est à fusionner : signalée, jamais
touchée.

    python scripts/relier_soeurs_sans_page.py                 # à blanc
    python scripts/relier_soeurs_sans_page.py --fiches 41802 46871
    python scripts/relier_soeurs_sans_page.py --apply         # backup + écriture
"""

import argparse
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

if sys.platform == "win32" and "pytest" not in sys.modules:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from src.config import DATA_DIR
from src.services.soeurs_sans_page import paires_a_relier

_REQUETE = (
    "SELECT t.id, t.artist_id, t.genius_id, t.title, t.duration, t.isrc, t.spotify_id, "
    "t.deezer_id, a.name AS artiste, a.genius_id AS artiste_genius_id "
    "FROM tracks t JOIN artists a ON a.id = t.artist_id ORDER BY a.name, t.id"
)


def lire_pistes(chemin: Path) -> list[dict]:
    with closing(sqlite3.connect(f"file:{chemin.as_posix()}?mode=ro", uri=True)) as base:
        base.row_factory = sqlite3.Row
        return [dict(r) for r in base.execute(_REQUETE)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    parser.add_argument("--fiches", type=int, nargs="+", help="ces seules fiches")
    args = parser.parse_args()

    paires = paires_a_relier(lire_pistes(Path(DATA_DIR) / "music_credits.db"))
    if args.fiches:
        paires = [p for p in paires if p.fiche["id"] in args.fiches]
    for p in paires:
        sort = f"DÉJÀ portée par #{p.deja} : à fusionner" if p.deja else "à relier"
        print(
            f"#{p.fiche['id']} {p.fiche['artiste']} « {p.fiche['title']} » ← "
            f"g{p.page['genius_id']} (#{p.page['id']} {p.page['artiste']} "
            f"« {p.page['title']} ») [{', '.join(p.preuves)}] : {sort}"
        )
    a_relier = [p for p in paires if not p.deja]
    print(f"{len(a_relier)} fiche(s) à relier, {len(paires) - len(a_relier)} à fusionner")
    if not args.apply:
        print("(à blanc — relancer avec --apply pour écrire)")
        return 0
    if not a_relier:
        return 0

    from src.api.genius_api import GeniusAPI
    from src.services.chimeres_genius import reposer_page
    from src.utils.data_manager import DataManager
    from src.utils.database_backup import get_backup_manager

    print(f"💾 Backup : {get_backup_manager().create_backup('before_relier_soeurs')}")
    genius, dm = GeniusAPI(), DataManager()
    for p in a_relier:
        chanson = genius.genius.song(p.page["genius_id"])["song"]
        statut = reposer_page(dm, genius, p.fiche["id"], p.fiche["artiste_genius_id"], chanson)
        print(f"#{p.fiche['id']} ⇒ {statut}")
        time.sleep(0.2)
    # Les données de la page (crédits, paroles) viennent de la ligne sœur.
    print(f"{len(dm.realigner_soeurs(appliquer=True))} famille(s) réalignée(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
