"""Deux profils Genius d'une même personne : le juge décide les paires (2026-12-18).

Depuis e74, deux ID Genius de personne ne se fondent jamais ; Genius a pourtant
des doublons (« Leoh » / « Leoh (FRA) »). Chaque paire d'ID sous un même nom
affiché (`identity_key`) passe au juge `profils_genius.juger_paire` (preuve
nécessaire, forte, contraire, de contexte). MEME et DEUX s'écrivent dans
`data/corrections/profils_genius.json` (origine `regle:<preuve>`) ; jamais par-
dessus une décision humaine. L'indécidable reste au panneau « À trancher »
(détecteur `profils_genius`).

Les profils (`GET /artists/{id}`) se lisent au BRUT ; `--relire` interroge
l'API Genius pour ceux qui manquent (quota partagé : pas pendant un lot).

    python scripts/reunir_profils_genius.py [--base <copie>] [--relire] [--artiste <id>]   # à blanc
    python scripts/reunir_profils_genius.py --apply                                        # écrit le fichier
"""

import argparse
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="écrit les décisions de la règle")
    parser.add_argument("--base", type=Path, help="autre base que data/music_credits.db")
    parser.add_argument("--brut", type=Path, help="autre brut que data/brut/brut.db")
    parser.add_argument("--relire", action="store_true", help="profils absents lus par l'API")
    parser.add_argument("--artiste", type=int, help="les seules fiches de cet artiste (id)")
    parser.add_argument(
        "--cache",
        type=Path,
        help="fichier JSON des profils relus (mesure sur une copie, brut en lecture seule)",
    )
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    from src.config import DATABASE_URL
    from src.utils import profils_genius as pg
    from src.utils.logger import configurer_journaux

    configurer_journaux()
    db_path = args.base or Path(DATABASE_URL.replace("sqlite:///", ""))
    print(f"Base : {db_path}")
    api = None
    if args.relire:
        from src.api.genius_api import GeniusAPI

        api = GeniusAPI()

    bilan: Counter = Counter()
    decisions = []
    with closing(sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)) as conn:
        paires = pg.paires_candidates(conn, args.artiste)
        print(f"Paires candidates (même nom affiché, deux ID, sans décision) : {len(paires)}")
        cache = (
            json.loads(args.cache.read_text("utf-8")) if args.cache and args.cache.exists() else {}
        )
        profils: dict = {}
        for a, b, _noms in paires:
            for g in (a, b):
                if g in profils:
                    continue
                profils[g] = pg.profil_au_brut(g, args.brut)
                if profils[g] is None and str(g) in cache:
                    profils[g] = pg.profil_de(cache[str(g)])
                if profils[g] is None and api is not None:
                    brut = api.profil_artiste(g)
                    profils[g] = pg.profil_de(brut) if brut else None
                    if brut:
                        cache[str(g)] = brut
        if args.cache:
            args.cache.write_text(json.dumps(cache, ensure_ascii=False), "utf-8")
        for a, b, noms in paires:
            v = pg.juger_en_base(conn, a, b, profils)
            bilan[f"{v.verdict}{' (' + v.preuve + ')' if v.preuve else ''}"] += 1
            marque = {pg.MEME: "🟰", pg.DEUX: "≠", pg.INDECIDABLE: "?"}[v.verdict]
            print(f"  {marque} {noms[0]} ({a}) / {noms[1]} ({b}) — {v.motif}")
            if v.verdict != pg.INDECIDABLE:
                decisions.append((a, b, noms, v))
    for libelle, n in bilan.most_common():
        print(f"  {libelle} : {n}")
    if not args.apply:
        print(f"\n{len(decisions)} décision(s) de la règle (à blanc — relancer avec --apply)")
        return 0
    ecrites = 0
    for a, b, noms, v in decisions:
        if pg.decider(a, b, v.verdict, origine=f"regle:{v.preuve}", noms=noms, motif=v.motif):
            ecrites += 1
    print(f"✅ {ecrites} décision(s) écrite(s) dans {pg.FICHIER}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
