"""Rattrapage HORS LIGNE : l'ID Genius de la personne de chaque crédit (e74).

Un crédit n'était gardé que par son nom : deux homonymes Genius au même nom
affiché se confondaient (« Lucci’ (FRA) », producteur 1839505, et « Lucci
(LTF) », rappeur 316221). Pour chaque crédit d'une fiche à page Genius, l'ID
est lu dans le détail `GET /songs/{id}` de cette page gardé au BRUT (aucun appel
réseau), par nom ET rôle (`credits_genius_ids.id_du_credit`) : nom exact, sinon
la même clé de lettres ; deux ID au même nom et au même rôle → laissé vide et
compté « ambigu ». Une ligne qui a déjà un ID n'est jamais touchée.

Les lignes HÉRITÉES (`heritage`) que leur propre page ne nomme pas prennent
l'ID que porte la même personne (nom exact, même rôle) ailleurs chez le même
artiste, si elle n'y en a qu'un.

    python scripts/poser_ids_genius_credits.py [--base <copie>] [--brut <brut.db>]   # à blanc
    python scripts/poser_ids_genius_credits.py --apply                               # backup, puis écrit
"""

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

_DETAIL = re.compile(r"^https://api\.genius\.com/songs/(\d+)(\?|$)")


def details_du_brut(chemin_brut: Path | None) -> dict[int, list[tuple]]:
    """`{page Genius: [(nom, libellé, ID)]}` de la lecture LA PLUS RÉCENTE du
    détail de chaque page, lu au brut en lecture seule."""
    from src.persistence import brut
    from src.utils.credits_genius_api import personnes_du_detail

    plus_recent: dict[int, tuple] = {}
    for requete, corps, _premiere, derniere in brut.parcourir("genius_api", chemin_brut):
        m = _DETAIL.match(requete)
        if not m:
            continue
        try:
            song = (json.loads(corps).get("response") or {}).get("song")
        except (ValueError, AttributeError):
            continue
        if not isinstance(song, dict) or not song.get("id"):
            continue
        page = int(song["id"])
        if page not in plus_recent or str(derniere) >= str(plus_recent[page][0]):
            plus_recent[page] = (derniere, personnes_du_detail(song))
    return {page: personnes for page, (_d, personnes) in plus_recent.items()}


def lire_credits(db_path: Path) -> list[tuple]:
    """`[(credit_id, Credit, page Genius, artist_id)]` des crédits sans ID, en
    lecture seule."""
    from src.utils.credit_sources import lignes_de_credit

    with closing(sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT c.*, t.genius_id AS page, t.artist_id AS artiste FROM credits c "
            "JOIN tracks t ON t.id = c.track_id "
            "WHERE c.name IS NOT NULL ORDER BY c.id"
        ).fetchall()
    rows = [dict(r) for r in rows]
    return [
        (i, c, r["page"], r["artiste"])
        for r, (i, c) in zip(rows, lignes_de_credit(rows), strict=True)
    ]


def calculer(lignes, details) -> tuple[dict[int, int], Counter, Counter]:
    """`(ids à poser, bilan, ambigus par nom)`."""
    from src.utils.credits_genius_ids import AMBIGU, id_du_credit
    from src.utils.version_heritage import est_herite

    a_poser: dict[int, int] = {}
    bilan: Counter = Counter()
    ambigus: Counter = Counter()
    heritees = []
    # (artiste, nom, rôle) → ID connus, pour les lignes héritées.
    connus: dict[tuple, set[int]] = defaultdict(set)
    for i, c, page, artiste in lignes:
        if c.genius_artist_id:
            bilan["déjà un ID"] += 1
            connus[(artiste, c.name, c.role)].add(c.genius_artist_id)
            continue
        if not page:
            bilan["fiche sans page Genius"] += 1
            continue
        personnes = details.get(int(page))
        if personnes is None:
            bilan["page sans détail au brut"] += 1
            continue
        verdict = id_du_credit(c, personnes)
        if verdict == AMBIGU:
            bilan["ambigu"] += 1
            ambigus[(c.name, c.role)] += 1
        elif verdict is None:
            if est_herite(c.source):
                heritees.append((i, c, artiste))
            else:
                bilan["la page ne le nomme pas à ce rôle"] += 1
        else:
            a_poser[i] = int(verdict)
            bilan[f"ID posé ({'genius' if c.source.startswith('genius') else 'autre source'})"] += 1
            connus[(artiste, c.name, c.role)].add(int(verdict))
    for i, c, artiste in heritees:
        ids = connus.get((artiste, c.name, c.role), set())
        if len(ids) == 1:
            a_poser[i] = next(iter(ids))
            bilan["ID posé (héritage, par l'artiste)"] += 1
        elif ids:
            bilan["ambigu"] += 1
            ambigus[(c.name, c.role)] += 1
        else:
            bilan["héritée, personne sans ID chez l'artiste"] += 1
    return a_poser, bilan, ambigus


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    parser.add_argument("--base", type=Path, help="autre base que data/music_credits.db")
    parser.add_argument("--brut", type=Path, help="autre brut que data/brut/brut.db")
    parser.add_argument("--liste", action="store_true", help="tous les noms ambigus")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    import src.utils.data_manager as module_dm
    from src.utils.database_backup import DatabaseBackupManager, get_backup_manager
    from src.utils.logger import configurer_journaux

    configurer_journaux()
    if args.base:
        module_dm.DATABASE_URL = f"sqlite:///{args.base.resolve().as_posix()}"
    dm = module_dm.DataManager()
    print(f"Base : {dm.db_path}")

    details = details_du_brut(args.brut)
    print(f"Détails de page au brut : {len(details)}")
    a_poser, bilan, ambigus = calculer(lire_credits(Path(dm.db_path)), details)
    for libelle, n in bilan.most_common():
        print(f"  {libelle} : {n}")
    if ambigus:
        print("Ambigus (nom, rôle) :")
        for (nom, role), n in ambigus.most_common(None if args.liste else 20):
            print(f"  {n:4} × « {nom} » ({role})")
    if not args.apply:
        print(f"\n{len(a_poser)} ligne(s) recevraient un ID (à blanc — relancer avec --apply)")
        return 0
    sauvegarde = (
        DatabaseBackupManager(
            db_path=str(dm.db_path), backup_dir=str(Path(dm.db_path).parent / "backups")
        )
        if args.base
        else get_backup_manager()
    )
    backup = sauvegarde.create_backup("before_poser_ids_genius_credits")
    if not backup:
        print("❌ Backup impossible — abandon (règle projet : jamais d'écriture sans backup).")
        return 1
    print(f"💾 Backup : {backup}")
    print(f"✅ {dm.poser_ids_genius_credits(a_poser)} ligne(s) ont reçu leur ID Genius")
    return 0


if __name__ == "__main__":
    sys.exit(main())
