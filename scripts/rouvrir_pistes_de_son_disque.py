"""Rouvrir les pistes d'un disque PROPRE marquées « normal » à tort (2026-12-03).

    python scripts/rouvrir_pistes_de_son_disque.py                 # à blanc (défaut)
    python scripts/rouvrir_pistes_de_son_disque.py --apply         # backup + écriture
    python scripts/rouvrir_pistes_de_son_disque.py --base copie.db # sur une autre base

Du 2026-11-03 au 2026-12-03, `politiques_revue._piste_d_un_autre_artiste` marquait
« normal » (pas de fiche) la piste « absente » que Deezer ne crédite pas à
l'artiste, MÊME sur un disque de l'artiste — contre la règle fondatrice : un
album de l'artiste récupère toutes ses pistes (*G-Code* de The Game, Aketo
« ARABE DÉPASSÉ », *Echelon* de Vald, *Got Purp?* de Big Boi…). Chaque « ✓ Normal »
de règle d'un écart Deezer dont le disque est crédité à l'artiste ou à une de ses
formations est rouvert (`revue_auto.rouvrir_normal_de_regle` : verdict ôté,
correction marquée défaite, signalement remis, PAS rendu à l'humain) ;
`python -m src.cli revue <artiste> --corriger` l'arbitre ensuite selon les règles
d'aujourd'hui. Le disque d'un tiers (R1, décision utilisateur 2026-11-13 :
*Classico*, BO de *Madden NFL 22*) n'est pas touché.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

DETECTEURS = ("deezer_absent", "deezer_album_absent")


def album_de(correction: dict) -> dict:
    """L'album Deezer des preuves, rangées dans la clé du cas."""
    cle = correction["cle"]
    try:
        preuves = json.loads(cle[cle.index("|{") + 1 :])
    except (ValueError, json.JSONDecodeError):
        return {}
    return (preuves.get("ecart") or {}).get("album") or {}


def ids_deezer_de(dm, artiste) -> set[int]:
    """L'ID Deezer de l'artiste et ceux de ses formations."""
    noms = {artiste.name, *dm.noms_des_formations(artiste.id)}
    ids = set()
    for nom in noms:
        a = dm.get_artist_by_name(nom)
        if a is not None and a.deezer_id:
            ids.add(int(a.deezer_id))
    return ids


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    parser.add_argument("--base", type=Path, help="autre base que data/music_credits.db")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    import src.utils.data_manager as module_dm
    from src.services.revue_auto import PREFIXE_REGLE, rouvrir_normal_de_regle
    from src.utils.database_backup import DatabaseBackupManager, get_backup_manager
    from src.utils.logger import configurer_journaux

    configurer_journaux()
    if args.base:
        module_dm.DATABASE_URL = f"sqlite:///{args.base.resolve().as_posix()}"
    dm = module_dm.DataManager()
    print(f"Base : {dm.db_path}")
    a_rouvrir, tiers = [], Counter()
    noms = {}
    for artiste in dm.artistes_de_la_base():
        corrections = [
            c
            for c in dm.corrections_revue(artiste.id)
            if c["detecteur"] in DETECTEURS and c["action"] == f"{PREFIXE_REGLE}normal"
        ]
        if not corrections:
            continue
        noms[artiste.id] = artiste.name
        ids = ids_deezer_de(dm, artiste)
        for c in corrections:
            album = album_de(c)
            if album.get("artist_id") in ids:
                a_rouvrir.append(c)
            else:
                tiers[(artiste.name, album.get("title"), album.get("artist_name"))] += 1
    par_artiste = Counter(noms[c["artist_id"]] for c in a_rouvrir)
    par_disque = Counter((noms[c["artist_id"]], album_de(c).get("title")) for c in a_rouvrir)
    print(f"{len(a_rouvrir)} cas d'un disque propre à rouvrir :")
    for (nom, disque), n in sorted(par_disque.items()):
        print(f"   {n:4}  {nom} — {disque}")
    print("Laissés (disque d'un tiers) :")
    for (nom, disque, credit), n in sorted(tiers.items(), key=str):
        print(f"   {n:4}  {nom} — {disque} ({credit})")
    if not args.apply or not a_rouvrir:
        print("(à blanc — relancer avec --apply pour écrire)")
        return 0
    sauvegarde = (
        DatabaseBackupManager(
            db_path=str(dm.db_path), backup_dir=str(Path(dm.db_path).parent / "backups")
        )
        if args.base
        else get_backup_manager()
    )
    backup = sauvegarde.create_backup("before_rouvrir_pistes_de_son_disque")
    if not backup:
        print("❌ Backup impossible — abandon (règle projet : jamais d'écriture sans backup).")
        return 1
    print(f"💾 Backup : {backup}")
    for c in a_rouvrir:
        rouvrir_normal_de_regle(dm, c)
    print(f"✅ {len(a_rouvrir)} cas rouverts. Puis, pour chaque artiste :")
    for nom in sorted(par_artiste):
        print(f'   python -m src.cli revue "{nom}" --corriger')
    return 0


if __name__ == "__main__":
    sys.exit(main())
