"""Recalcule les colonnes DÉRIVÉES de toutes les fiches (ou de celles d'un
artiste) depuis ce qui les fonde : observations, vidéos, paroles, ID Spotify ; puis,
sur toute la base, le total YouTube Music des disques et les numéros de piste que leur
liste Deezer gardée donne (ce qu'une fin de run fait aussi).

    python scripts/rematerialiser.py                    # à blanc (défaut)
    python scripts/rematerialiser.py --artiste Booba    # un artiste
    python scripts/rematerialiser.py --fiches 12,34     # ces fiches
    python scripts/rematerialiser.py --apply            # backup + écriture

Amorce du chantier A de l'audit du 2026-10-11 (`TrackRepository.rematerialiser`).
"""

import argparse
import collections
import sys

from src.persistence import brut
from src.utils import totaux_spotify_deduits as deduits
from src.utils.data_manager import DataManager
from src.utils.database_backup import get_backup_manager
from src.utils.logger import configurer_journaux
from src.utils.numeros_de_piste import fiches_a_numeroter, numeroter, pistes_a_numeroter
from src.utils.totaux_ytm import remettre_a_jour, totaux_perimes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    parser.add_argument(
        "--artiste",
        action="append",
        help="limiter à cet artiste (nom exact en base) ; répétable",
    )
    parser.add_argument("--fiches", help="limiter à ces fiches (ID séparés par des virgules)")
    args = parser.parse_args()
    configurer_journaux()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    dm = DataManager()
    ids = None
    if args.artiste:
        ids = []
        for nom in args.artiste:
            artiste = dm.get_artist_by_name(nom)
            if artiste is None:
                # Un artiste pas encore en base n'a rien à recalculer ; une faute de
                # frappe se voit. Le contrôle des lots lit le compte, qui reste dit.
                print(f"⚠ Artiste inconnu : {nom}")
                continue
            ids += [t.id for t in dm.get_artist_tracks(artiste.id)]
    if args.fiches:
        ids = [int(i) for i in args.fiches.split(",") if i.strip()]

    changements = dm.rematerialiser(ids)
    par_colonne = collections.Counter(c for d in changements.values() for c in d)
    print(f"{len(changements)} fiche(s) changent : {dict(par_colonne)}")
    # Ce qui se déduit des fiches d'un disque, sur toute la base quel que soit le filtre.
    with dm.engine.connect() as conn:
        totaux = totaux_perimes(conn)
        spotify = deduits.totaux_a_deduire(conn)
        places = pistes_a_numeroter(conn, brut.chemin_lu())
        places += fiches_a_numeroter(conn, brut.chemin_lu())
    print(
        f"{len(totaux)} total(aux) YouTube Music et {len(spotify)} total(aux) Spotify de disque, "
        f"{len(places)} numéro(s) à poser"
    )
    if not args.apply or not (changements or totaux or places):
        print("(à blanc — relancer avec --apply pour écrire)")
        return 0
    backup = get_backup_manager().create_backup("before_rematerialiser")
    if not backup:
        print("❌ Backup impossible — abandon.")
        return 1
    print(f"💾 Backup : {backup}")
    print(f"✅ {len(dm.rematerialiser(ids, appliquer=True))} fiche(s) recalculée(s).")
    print(
        f"💿 {remettre_a_jour(dm.engine)} total(aux) YouTube Music et "
        f"{deduits.remettre_a_jour(dm.engine)} Spotify de disque, "
        f"🔢 {numeroter(dm.engine)} numéro(s)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
