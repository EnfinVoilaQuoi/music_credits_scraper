"""Les morceaux datés du jour où leur label les a REMIS en ligne sur Deezer.

    python scripts/corriger_dates_remise_en_ligne.py                  # à blanc (défaut)
    python scripts/corriger_dates_remise_en_ligne.py --base copie.db  # à blanc sur une copie
    python scripts/corriger_dates_remise_en_ligne.py --apply          # backup + écriture

*Sales Gones* d'Anton Serra est de 2012, dix de ses pistes disaient 2022. La page Deezer
GARDÉE de chaque piste porte la date de son album : c'est elle qui devient l'observation
(`utils.dates_parutions.date_de_piste_deezer`). Les fiches datées par Genius ne bougent pas,
sauf si leur page Genius gardée dit elle-même une autre date.
"""

import argparse
import sys
from contextlib import closing

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from src.enrichment.observation import Observation
from src.services.familles_audit.modele import _connexion, _pistes
from src.services.familles_audit.pages_gardees import dates_a_corriger, parutions_a_corriger


def _parutions(base) -> list[tuple[int, int, str, str, str]]:
    with closing(_connexion(base)) as c:
        return parutions_a_corriger(c, {t["artist_id"] for t in _pistes(c, None)})


def _montrer_les_parutions(base) -> None:
    parutions = _parutions(base)
    for rid, _aid, titre, date, juste in parutions:
        print(f"   r{rid} « {titre} » : {date} → {juste}")
    print(f"{len(parutions)} parution(s) de même, et celles que leurs fiches confirmaient à tort")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="backup puis écriture")
    parser.add_argument("--base", help="une copie de la base (à blanc seulement)")
    args = parser.parse_args(argv)
    if args.apply and args.base:
        parser.error("--apply écrit dans la vraie base : sans --base")

    from src.utils.data_manager import DataManager

    dm = None if args.base else DataManager()
    with closing(_connexion(args.base or dm.db_path)) as c:
        pistes = _pistes(c, None)
        trouvees = [
            (t["id"], t["artiste"], t["title"], source, date, juste)
            for t, source, date, juste in dates_a_corriger(c, pistes)
        ]
    for tid, artiste, titre, source, date, juste in trouvees:
        print(f"   #{tid} {artiste} — {titre} : {date} → {juste} ({source})")
    print(f"{len(trouvees)} date(s) de sortie démenties par leur page")
    _montrer_les_parutions(args.base or dm.db_path)
    if not args.apply:
        print("À blanc : rien n'est écrit (--apply pour appliquer).")
        return 0

    from src.utils.database_backup import get_backup_manager

    if not get_backup_manager().create_backup("before_dates_remise_en_ligne"):
        print("❌ Sauvegarde impossible : rien n'est écrit.")
        return 1
    for tid, _artiste, _titre, source, _date, juste in trouvees:
        dm.upsert_observations(tid, [Observation("release_date", juste, source)])
    # Relues APRÈS les fiches : leur nouvelle date ne confirme plus celle de la parution.
    parutions = _parutions(dm.db_path)
    dm.corriger_dates_de_parutions({p[0]: p[4] for p in parutions})
    print(f"✅ {len(trouvees)} fiche(s) et {len(parutions)} parution(s) corrigées")
    return 0


if __name__ == "__main__":
    sys.exit(main())
