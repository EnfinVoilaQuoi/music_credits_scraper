"""Retire les crédits lus dans un texte dont le NOM garde un libellé de poste
(`credits_description.libelle_dans_le_nom` = poste) : « Lindis. Make up: Emy
Lee » en réalisateur, « produit par Bien Vu », « Recorded by JA7 » (2026-12-15).
Même juge et mêmes sources que la famille d'audit `credit_libelle_dans_le_nom`.

    python scripts/retirer_credits_libelle_dans_le_nom.py                 # à blanc (défaut)
    python scripts/retirer_credits_libelle_dans_le_nom.py --apply         # backup + écriture
    python scripts/retirer_credits_libelle_dans_le_nom.py --base copie.db # sur une autre base

Un autre « X : Y » (« MENTALITY : A.a ») est listé, jamais retiré : rien ne
prouve qu'il est faux. Les lecteurs ne produisent plus ces noms (le clip les
refuse, la Topic retire l'introducteur) : une relecture ne les rend pas.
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

    from sqlalchemy import bindparam, text

    import src.utils.data_manager as module_dm
    from src.services.audit import SOURCES_DE_TEXTE
    from src.utils.credits_description import POSTE_DANS_LE_NOM, libelle_dans_le_nom
    from src.utils.logger import configurer_journaux

    configurer_journaux()
    if args.base:
        module_dm.DATABASE_URL = f"sqlite:///{args.base.resolve().as_posix()}"
    dm = module_dm.DataManager()
    print(f"Base : {dm.db_path}")

    def lire() -> tuple[list[dict], list[dict]]:
        requete = text(
            "SELECT c.id, c.track_id, c.name, c.role, c.source, t.title FROM credits c "
            "JOIN tracks t ON t.id = c.track_id WHERE c.source IN :sources ORDER BY c.id"
        ).bindparams(bindparam("sources", expanding=True))
        with dm.engine.connect() as conn:
            lignes = [
                dict(r)
                for r in conn.execute(requete, {"sources": list(SOURCES_DE_TEXTE)}).mappings()
            ]
        verdicts = [(r, libelle_dans_le_nom(r["name"])) for r in lignes]
        retirer = [r for r, v in verdicts if v == POSTE_DANS_LE_NOM]
        laisser = [r for r, v in verdicts if v and v != POSTE_DANS_LE_NOM]
        return retirer, laisser

    cas, laisses = lire()
    for r in laisses:
        print(f"  (laissé) #{r['track_id']} {r['title']} : {r['role']} {r['name']!r}")
    print(f"{len(cas)} crédit(s) à retirer :")
    for r in cas:
        print(f"  #{r['track_id']} {r['title']} : {r['role']} {r['name']!r} ({r['source']})")
    if not args.apply or not cas:
        print("(à blanc — relancer avec --apply pour écrire)")
        return 0
    if not _sauvegarder(dm, args, "before_retirer_credits_libelle_dans_le_nom"):
        return 1
    _, retires = dm.reclasser_credits({}, [r["id"] for r in cas])
    reste, _ = lire()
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
