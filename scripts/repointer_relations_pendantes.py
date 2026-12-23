"""Repointe les relations (`tracks.relationships`) qui visent une fiche disparue.

Jusqu'au 2026-12-23, une fusion ou une suppression ne repointait pas les
relations des AUTRES fiches (A7 de la revue du 2026-12-22) : 13 en base, vers 9
fiches fusionnées en novembre et décembre 2026. Chacune est retrouvée par ses
IDENTIFIANTS, lus dans une sauvegarde d'avant sa fusion et portés aujourd'hui par
la fiche gardée — pas par son titre, qui laissait un doute (Nessbeal a deux
fiches « Tu vois c'que je veux dire »).

    python scripts/repointer_relations_pendantes.py            # à blanc (défaut)
    python scripts/repointer_relations_pendantes.py --apply    # backup + écriture

Puis l'audit : famille `orphelin` (« relations : … sans fiche »).
"""

import argparse
import sys

from src.utils.data_manager import DataManager
from src.utils.database_backup import get_backup_manager
from src.utils.logger import configurer_journaux

#: Fiche disparue → (fiche qui l'a absorbée, identifiant commun).
FUSIONS: dict[int, tuple[int, str]] = {
    25915: (25464, "ISRC FRPIW2001030, Deezer 999839972"),
    30150: (30027, "ISRC FRY689700490, Deezer 73956350"),
    30235: (30130, "ISRC FRZ119110132, Deezer 1385374832"),
    30365: (30351, "ISRC FRZ089100590, Deezer 2188827"),
    30398: (30301, "ISRC FRZ089801070, Deezer 870858"),
    33375: (32785, "ISRC FRUM71402302, Deezer 89359827"),
    34541: (34492, "Spotify 4TEg9vpOqpOmCzAsSnPQZe"),
    34556: (34428, "ISRC FRY680300186, Deezer 365911731"),
    50761: (50685, "ISRC FR8GV2004510, Deezer 919403022"),
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="écrit (backup automatique avant)")
    args = parser.parse_args()
    configurer_journaux()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    dm = DataManager()
    pendantes = dm.relations_pendantes()
    for p in pendantes:
        vers = FUSIONS.get(p["vise"])
        suite = f"→ #{vers[0]} ({vers[1]})" if vers else "→ fusion inconnue, laissée"
        print(f"#{p['track_id']} « {p['titre']} » : {p['type']} #{p['vise']} {suite}")
    a_faire = {p["vise"]: FUSIONS[p["vise"]][0] for p in pendantes if p["vise"] in FUSIONS}
    print(f"{len(pendantes)} relation(s) pendante(s), {len(a_faire)} fiche(s) disparue(s) connues")
    if not args.apply:
        print("(à blanc — relancer avec --apply pour écrire)")
        return 0
    if not a_faire:
        return 0
    backup = get_backup_manager().create_backup("before_repointer_relations_pendantes")
    print(f"💾 Backup : {backup}")
    dm.repointer_relations(a_faire)
    print(f"✅ Il en reste {len(dm.relations_pendantes())}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
