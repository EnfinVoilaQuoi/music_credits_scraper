"""Décisions de l'utilisateur du 2026-12-08 sur Nessbeal, par les gestes du panneau
« À trancher » (mêmes écrivains que la fenêtre Décisions) :

- le disque éponyme de 2020 est un best-of (22 fiches de 2002 à 2011, prises à
  trois mixtapes et ailleurs) : ses 3 cas « 💽 même projet ? » avec *Nessbeal
  Mix-tape*, *Mix tape 2* et *Mixtape 3* reçoivent « ✓ Normal » (séparés) ;
- « Chez-toi c'est chez-moi » (Rim'K & Nessbeal, 2009 ; piste Deezer sur
  *Maghreb United*) : « 💿 Sortir du disque » « Nessbeal », où seul Genius la range
  (refus `parution` : la page Genius ne repose plus le lien).

Refuse d'agir si le panneau ne montre pas exactement ces 4 cas.

    python scripts/ponctuels/nessbeal_20261208.py           # à blanc
    python scripts/ponctuels/nessbeal_20261208.py --apply   # backup + écriture
"""

from __future__ import annotations

import argparse
import sys

from src.services import revue_actions
from src.services.revue import analyser
from src.utils.data_manager import DataManager


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="écrire (défaut : à blanc)")
    args = parser.parse_args()
    dm = DataManager()
    artiste = dm.get_artist_by_name("Nessbeal")
    if artiste is None:
        print("Nessbeal absent de la base")
        return 1
    revue = analyser(dm, artiste)
    projets = [
        c
        for c in revue.actifs
        if c.detecteur == "meme_projet" and c.morceau.startswith("Nessbeal / Nessbeal Mix")
    ]
    hors = [
        c
        for c in revue.actifs
        if c.detecteur == "hors_du_disque" and c.morceau.startswith("Chez-toi c")
    ]
    for c in projets + hors:
        print(f"{c.detecteur} | {c.morceau} | {c.motif[:110]}")
    if len(projets) != 3 or len(hors) != 1:
        print(f"Attendu 3 « même projet ? » et 1 « hors du disque » : {len(projets)} / {len(hors)}")
        return 2
    if not args.apply:
        print("À blanc : rien d'écrit (--apply pour appliquer).")
        return 0
    from src.utils.database_backup import get_backup_manager

    print(f"💾 Backup : {get_backup_manager().create_backup('before_decisions_nessbeal')}")
    for c in projets:
        dm.trancher_cas(artiste.id, c.detecteur, c.cle, morceau=c.morceau, motif=c.motif)
        print(f"✓ Normal : {c.morceau}")
    ctx = revue_actions.ContexteAction(dm, artiste, {t.id: t for t in artiste.tracks or []})
    action = next(a for a in revue_actions.actions_pour(hors[0]) if a.code == "sortir_du_disque")
    print(revue_actions.executer(action, ctx, hors[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
