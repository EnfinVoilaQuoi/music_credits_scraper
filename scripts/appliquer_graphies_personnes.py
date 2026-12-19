"""Rattrapage : les graphies d'une même personne décidées à la main valent partout.

`data/corrections/graphies.json` (`src/utils/graphies_personnes.py`, 2026-12-14)
réunit des graphies qu'aucune lettre ne réunit (« Shiruken » / « Shiruken
Music », « Dkz Records » / « DKZ Record »). L'écrivain les applique à chaque
crédit qu'il écrit ; ce script le fait pour les crédits DÉJÀ en base, sur toute
la base, lignes sœurs comprises (chacune porte ses lignes) : deux lignes d'une
même personne au même rôle se fondent, une ligne restée seule sous une autre
graphie prend la graphie gardée — la graphie de sa source reste dans
`credits.graphies` (e71). Même écrivain que `scripts/fondre_graphies_credits.py`
(`credit_sources.fondre_graphies_en_base`).

    python scripts/appliquer_graphies_personnes.py [--base <copie>]   # à blanc
    python scripts/appliquer_graphies_personnes.py --apply            # backup, puis écrit
"""

import argparse
import sys
from collections import Counter
from pathlib import Path


def bilan(changes: dict[int, list[tuple]]) -> Counter:
    """`{(nom avant, rôle, détail, source, nom après | None): nb de lignes}`."""
    compte: Counter = Counter()
    for lignes in changes.values():
        for (nom, role, detail, source), apres in lignes:
            compte[nom, role, detail or "", source, apres] += 1
    return compte


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    parser.add_argument("--base", type=Path, help="autre base que data/music_credits.db")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    import src.utils.data_manager as module_dm
    from src.utils.database_backup import DatabaseBackupManager, get_backup_manager
    from src.utils.graphies_personnes import FICHIER, lire
    from src.utils.logger import configurer_journaux

    configurer_journaux()
    personnes = lire()  # illisible ou invalide : lève, rien n'est fait
    print(f"Décisions : {FICHIER} ({len(personnes)} personne(s))")
    for p in personnes:
        portee = [", ".join(sorted(p.roles)) if p.roles else "tous rôles"]
        if p.sources:
            portee.append("sources " + ", ".join(sorted(p.sources)))
        if p.artistes:
            portee.append("chez " + ", ".join(sorted(p.artistes)))
        autres = ", ".join(f"« {a} »" for a in p.autres)
        print(f"  « {p.garder} » ≡ {autres} ({' ; '.join(portee)})")
    if args.base:
        module_dm.DATABASE_URL = f"sqlite:///{args.base.resolve().as_posix()}"
    dm = module_dm.DataManager()
    print(f"Base : {dm.db_path}")

    changes = dm.fiches_aux_graphies_decidees()
    compte = bilan(changes)
    fondues = sum(n for k, n in compte.items() if k[4] is None)
    renommees = sum(n for k, n in compte.items() if k[4] is not None)
    print(f"{len(changes)} fiche(s) : {fondues} ligne(s) fondue(s), {renommees} renommée(s)")
    for (nom, role, detail, source, apres), n in sorted(compte.items(), key=str):
        role_lu = f"{role} : {detail}" if detail else role
        geste = f"renommée « {apres} »" if apres else "fondue"
        print(f"  {n:4} × « {nom} » [{role_lu}] ({source}) → {geste}")
    if not args.apply or not changes:
        if not args.apply:
            print("\n(à blanc — relancer avec --apply pour écrire)")
        return 0
    sauvegarde = (
        DatabaseBackupManager(
            db_path=str(dm.db_path), backup_dir=str(Path(dm.db_path).parent / "backups")
        )
        if args.base
        else get_backup_manager()
    )
    backup = sauvegarde.create_backup("before_appliquer_graphies_personnes")
    if not backup:
        print("❌ Backup impossible — abandon (règle projet : jamais d'écriture sans backup).")
        return 1
    print(f"💾 Backup : {backup}")
    dm.fondre_graphies_credits(changes)
    from src.services import heritage_perime

    n = heritage_perime.retirer_heritages_perimes(dm)
    print(f"✅ héritage recalculé : {n} crédit(s) hérité(s) sans source retiré(s)")
    reste = dm.fiches_aux_graphies_decidees()
    print(f"✅ Appliqué ; reste {len(reste)} fiche(s) à changer")
    return 0 if not reste else 2


if __name__ == "__main__":
    sys.exit(main())
