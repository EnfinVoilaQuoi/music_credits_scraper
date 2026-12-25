"""Défait UNE fusion de fiches depuis son journal (`data/fusions/`), sans restaurer la base.

    python scripts/defaire_fusion.py --liste [texte]              # les fusions journalisées
    python scripts/defaire_fusion.py <journal.json.gz>            # à blanc
    python scripts/defaire_fusion.py <journal.json.gz> --apply
    python scripts/defaire_fusion.py <journal.json.gz> --apply --malgre-ecarts

Exact si rien n'a changé depuis. Sinon les lignes changées sont montrées, et
`--malgre-ecarts` rend la fiche absorbée comme elle était, en laissant à la gardée
ce qu'elle a reçu depuis (dont, peut-être, ce qui venait de l'absorbée : à relire).
La consigne de fusion est retirée. Une RÈGLE qui avait fusionné ces fiches peut
recommencer : consigner alors le refus. Journal écrit par `merge_tracks` (2026-12-22) :
une fusion plus ancienne ne se défait que depuis une sauvegarde.
"""

import argparse
import sqlite3
import sys
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from src.utils import journal_fusions as jf
from src.utils.corrections_fiches import oublier_fusion
from src.utils.database_backup import DatabaseBackupManager
from src.utils.logger import configurer_journaux


def _fiche(contenu: dict, ident: int) -> dict:
    return next(
        (
            x["avant"]
            for x in contenu["lignes"]
            if x["table"] == "tracks" and x["rowid"] == ident and x["avant"]
        ),
        {},
    )


def _resume(chemin: Path, contenu: dict) -> str:
    absorbee, gardee = (_fiche(contenu, contenu[c]) for c in ("absorbee", "gardee"))
    return (
        f"{chemin.name}\n   {contenu['le']} : #{contenu['absorbee']} « {absorbee.get('title')} » "
        f"→ #{contenu['gardee']} « {gardee.get('title', '(inchangée)')} », {len(contenu['lignes'])} ligne(s)"
    )


def lister(dossier: Path, texte: str) -> int:
    for chemin in sorted(dossier.glob("*.json.gz")):
        ligne = _resume(chemin, jf.lire(chemin))
        if texte.lower() in ligne.lower():
            print(ligne)
    return 0


def defaire(dm, chemin: Path, *, apply: bool, malgre_ecarts: bool) -> int:
    contenu = jf.lire(chemin)
    print(_resume(chemin, contenu))
    with dm.engine.connect() as conn:
        plan = jf.planifier(conn.connection.driver_connection, contenu)
    print(f"{len(plan.a_ecrire)} ligne(s) à rendre, {len(plan.ecarts)} changée(s) depuis")
    for e in plan.ecarts:
        print(f"   changée depuis : {e['table']} #{e['rowid']}")
    for b in plan.bloquants:
        print(f"   ❌ {b}")
    if plan.bloquants:
        print("Impossible de défaire depuis le journal : reprendre une sauvegarde.")
        return 1
    if plan.ecarts and not malgre_ecarts:
        print("Relire les écarts, puis --malgre-ecarts pour rendre quand même la fiche absorbée.")
        return 1 if apply else 0
    if not apply:
        return 0
    print(
        f"💾 Backup : {DatabaseBackupManager(str(dm.db_path)).create_backup('before_defaire_fusion')}"
    )
    absorbee = _fiche(contenu, contenu["absorbee"])
    try:
        n = dm.defaire_fusion(plan)
        with dm.engine.begin() as conn:
            retirees = oublier_fusion(
                conn, absorbee.get("genius_id"), absorbee.get("title"), absorbee.get("album")
            )
    except (SQLAlchemyError, sqlite3.Error) as e:
        print(f"❌ Rien n'est défait : {e}")
        return 1
    # Consigne écrite avec la fusion (2026-12-24) : rendue avec le journal.
    retirees += sum(li["table"] == "corrections" for li in plan.a_ecrire)
    print(f"✅ Fusion défaite : {n} ligne(s) rendue(s), {retirees} consigne(s) retirée(s)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("journal", nargs="?", type=Path, help="fichier de `data/fusions/`")
    parser.add_argument("--liste", nargs="?", const="", metavar="TEXTE", help="lister (filtre)")
    parser.add_argument("--apply", action="store_true", help="écrit (sinon à blanc)")
    parser.add_argument("--malgre-ecarts", action="store_true")
    args = parser.parse_args(argv)
    if args.journal is None and args.liste is None:
        parser.error("un journal, ou --liste")
    configurer_journaux()
    from src.utils.data_manager import DataManager

    dm = DataManager()
    dossier = jf.dossier_du_journal(dm.db_path)
    if args.liste is not None:
        return lister(dossier, args.liste)
    chemin = args.journal if args.journal.exists() else dossier / args.journal.name
    if not chemin.exists():
        print(f"❌ Journal introuvable : {chemin}")
        return 1
    return defaire(dm, chemin, apply=args.apply, malgre_ecarts=args.malgre_ecarts)


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
