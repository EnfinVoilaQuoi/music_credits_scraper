"""Retire les « producteurs » lus dans une description de clip que le juge
d'aujourd'hui refuse (`credits_description._producteur_plausible`) : une ligne
« Prod coordinator: Lucas Courtin » donnait le producteur « coordinator: Lucas
Courtin » (Panorama de Jazzy Bazz, 2026-12-14).

    python scripts/retirer_producteurs_de_clip.py                 # à blanc (défaut)
    python scripts/retirer_producteurs_de_clip.py --apply         # backup + écriture
    python scripts/retirer_producteurs_de_clip.py --base copie.db # sur une autre base

Seuls les crédits `Producer` de source `youtube_clip` sont jugés ; le lecteur ne
les produit plus, une relecture ne les rend donc pas.
"""

import argparse
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    parser.add_argument("--base", type=Path, help="autre base que data/music_credits.db")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    from sqlalchemy import text

    import src.utils.data_manager as module_dm
    from src.utils.credits_description import _producteur_plausible
    from src.utils.logger import configurer_journaux

    configurer_journaux()
    if args.base:
        module_dm.DATABASE_URL = f"sqlite:///{args.base.resolve().as_posix()}"
    dm = module_dm.DataManager()
    print(f"Base : {dm.db_path}")

    def cas_a_retirer() -> list[dict]:
        with dm.engine.connect() as conn:
            lignes = conn.execute(
                text(
                    "SELECT c.id, c.track_id, c.name, t.title FROM credits c "
                    "JOIN tracks t ON t.id = c.track_id "
                    "WHERE c.source = 'youtube_clip' AND c.role = 'Producer' ORDER BY c.id"
                )
            ).mappings()
            return [
                dict(ligne)
                for ligne in lignes
                if not _producteur_plausible(ligne["name"]) and not _titre_et_nom(ligne)
            ]

    def _titre_et_nom(ligne) -> bool:
        # « MENTALITY : A.a » : un morceau et son producteur, peut-être juste ;
        # listé, jamais retiré (rien ne prouve qu'il est faux).
        avant = ligne["name"].split(":", 1)[0].strip().casefold()
        if avant and avant == (ligne["title"] or "").strip().casefold():
            print(f"  (laissé) #{ligne['track_id']} {ligne['title']} : {ligne['name']!r}")
            return True
        return False

    cas = cas_a_retirer()
    print(f"{len(cas)} crédit(s) à retirer :")
    for c in cas:
        print(f"  #{c['track_id']} {c['title']} : {c['name']!r}")
    if not args.apply or not cas:
        print("(à blanc — relancer avec --apply pour écrire)")
        return 0
    if not _sauvegarder(dm, args, "before_retirer_producteurs_de_clip"):
        return 1
    _, retires = dm.reclasser_credits({}, [c["id"] for c in cas])
    reste = cas_a_retirer()
    print(f"✅ {retires} ligne(s) retirée(s) ; reste {len(reste)}.")
    return 0 if not reste else 2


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
