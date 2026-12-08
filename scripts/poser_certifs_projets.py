"""Pose les certifs d'ALBUM sur les PROJETS de toute la base (e72), hors ligne.

La table `projet_certifications` naît vide (e72) ; l'étape certifs la remplit
artiste par artiste. Ce script la remplit d'un coup, et recopie sur chaque fiche
les certifs d'album héritées de ses projets (`utils/certifs_projets`) — même
écrivain que l'étape certifs, même matcher (CSV clean).

    python scripts/poser_certifs_projets.py                     # à blanc : bilan seul
    python scripts/poser_certifs_projets.py --artiste Kanye     # un artiste (sous-chaîne)
    python scripts/poser_certifs_projets.py --base copie.db     # sur une copie
    python scripts/poser_certifs_projets.py --apply             # backup + écriture

À blanc, rien n'est écrit ; le bilan compte les projets certifiés et les fiches
dont les certifs d'album changeraient.
"""

import argparse
import json
import sys
from pathlib import Path


def _empreinte(entrees) -> str:
    return json.dumps(
        sorted(
            (e.get("body"), e.get("title"), e.get("certification"), e.get("certification_date"))
            for e in entrees or []
        ),
        default=str,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    parser.add_argument("--base", type=Path, help="autre base que data/music_credits.db")
    parser.add_argument("--artiste", help="limite à un artiste (sous-chaîne du nom)")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    import src.utils.data_manager as module_dm
    from src.utils.logger import configurer_journaux

    configurer_journaux()
    if args.base:
        module_dm.DATABASE_URL = f"sqlite:///{args.base.resolve().as_posix()}"
    dm = module_dm.DataManager()
    print(f"Base : {dm.db_path}")
    if args.apply and not _sauvegarder(dm, args, "before_poser_certifs_projets"):
        return 1

    from src.models import Artist
    from src.services.certifs import options_de_pose
    from src.utils import certifs_projets
    from src.utils.cert_matcher import get_cert_matcher

    matcher = get_cert_matcher()
    total = {"artistes": 0, "projets": 0, "gagnent": 0, "perdent": 0, "changent": 0}
    for nom in sorted(dm.get_artist_names()):
        if args.artiste and args.artiste.lower() not in nom.lower():
            continue
        a = dm.get_artist_by_name(nom)
        if a is None or a.id is None:
            continue
        fiches = dm.get_artist_tracks(a.id)
        avant = {t.id: _empreinte(t.certs.album_entries) for t in fiches}
        for t in fiches:
            t.certs.needs_write = True
        artiste = Artist(name=nom, id=a.id)
        n = certifs_projets.poser(
            dm,
            artiste,
            fiches,
            matcher,
            persister=args.apply,
            **options_de_pose(dm, a.id, nom),
        )
        total["artistes"] += 1
        total["projets"] += n
        for t in fiches:
            apres = _empreinte(t.certs.album_entries)
            if apres == avant[t.id]:
                continue
            if avant[t.id] == "[]":
                total["gagnent"] += 1
            elif apres == "[]":
                total["perdent"] += 1
            else:
                total["changent"] += 1
            if args.apply:
                dm.record_certifications(t.id, t.certs.entries, t.certs.album_entries)
    print(
        f"{total['artistes']} artiste(s), {total['projets']} projet(s) certifié(s) ; fiches : "
        f"{total['gagnent']} gagnent, {total['perdent']} perdent tout, "
        f"{total['changent']} changent."
    )
    if not args.apply:
        print("(à blanc — relancer avec --apply pour écrire)")
    return 0


def _sauvegarder(dm, args, nom: str) -> bool:
    from src.utils.database_backup import DatabaseBackupManager, get_backup_manager

    sauvegarde = (
        DatabaseBackupManager(
            db_path=str(dm.db_path), backup_dir=str(Path(dm.db_path).parent / "backups")
        )
        if args.base
        else get_backup_manager()
    )
    backup = sauvegarde.create_backup(nom)
    if not backup:
        print("❌ Backup impossible — abandon.")
        return False
    print(f"💾 Backup : {backup}")
    return True


if __name__ == "__main__":
    sys.exit(main())
