"""Confronte chaque `spotify_id` de la base au morceau que Spotify sert pour lui.

Pourquoi : l'identité d'un enregistrement n'était ni correcte ni vérifiée. Le
garde-fou historique contrôlait l'UNICITÉ d'un ID — « est-il déjà pris ? » — et
jamais sa JUSTESSE — « est-ce le bon morceau ? ». Mesuré le 2026-09-08 :
**52 des 152 IDs écrits par un run réel (34 %) désignaient le morceau de
quelqu'un d'autre**, tous parfaitement uniques.

Le garde-fou de justesse est posé (`src/utils/spotify_identity.py`), mais la
donnée déjà écrite ne se corrige pas toute seule : ce script la RELIT.

L'oracle est la page **`/embed/track/{id}`, server-rendered** : titre, artistes
et durée en `requests` NU — ni Playwright, ni patchright. La page `/track/{id}`
ne convient pas : c'est une application JS dont le `<title>` vaut « Spotify »
avant rendu (c'est ce qui rendait `get_spotify_page_title` muet).

**Aucune règle n'est réimplémentée ici** : le verdict vient d'`identite_concorde`,
le même prédicat que le garde-fou. Corriger le prédicat corrige ce script — même
principe que `repair_certifications.py`, qui rejoue `apply_certifications`.

Usage :
    python scripts/audit_spotify_ids.py                      # toute la base
    python scripts/audit_spotify_ids.py --artiste SCH
    python scripts/audit_spotify_ids.py --json ecarts.json   # pour la réparation
    python scripts/audit_spotify_ids.py --hors-ligne         # rejoue le brut, sans réseau

`--hors-ligne` rejoue les pages embed GARDÉES (`data/brut/brut.db`, chantier E) :
une règle changée (l'URI d'artiste des homonymes, 2026-10-14) se mesure sur
toute la base sans une requête. Un ID dont l'embed n'a jamais été gardé est
compté « illisible ».
"""

import argparse
import contextlib
import json
import sys

from src.utils.seuils_durees import MEME_ENREGISTREMENT_S

# Fix encodage Windows (règle projet : reconfigure, jamais de re-wrapping)
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


from src.utils.data_manager import DataManager
from src.utils.spotify_audit import lignes_a_verifier, verifier_lignes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artiste", help="Limiter à un artiste (nom exact en base)")
    parser.add_argument("--limite", type=int, help="Nombre maximum d'IDs à vérifier")
    parser.add_argument(
        "--tolerance",
        type=int,
        default=MEME_ENREGISTREMENT_S,
        help=f"Écart de durée toléré, en secondes (défaut {MEME_ENREGISTREMENT_S})",
    )
    parser.add_argument("--pause", type=float, default=0.2, help="Pause entre deux requêtes")
    parser.add_argument("--json", help="Écrit les écarts dans ce fichier (pour la réparation)")
    parser.add_argument(
        "--hors-ligne",
        action="store_true",
        help="Rejoue les pages embed gardées (brut) au lieu d'interroger Spotify",
    )
    args = parser.parse_args()

    dm = DataManager()
    lignes = lignes_a_verifier(dm.engine, args.artiste, args.limite)
    print(f"🔎 {len(lignes)} identifiant(s) à vérifier sur l'embed Spotify\n")

    def avancement(faits: int, total: int) -> None:
        if faits % 50 == 0:
            print(f"   … {faits}/{total}")

    # Le balayage vit dans `spotify_audit` : la fenêtre GUI « Vérifier les
    # identifiants Spotify » l'emprunte aussi, et deux copies d'un verdict
    # divergent. Une page illisible n'accuse personne — elle est comptée à
    # part, même raisonnement qu'`absent` côté observabilité.
    from src.persistence import brut

    with brut.rejeu() if args.hors_ligne else contextlib.nullcontext():
        rapport = verifier_lignes(
            lignes,
            tolerance=args.tolerance,
            pause=0 if args.hors_ligne else args.pause,
            progression=avancement,
        )
    ecarts = rapport["ecarts"]
    illisibles = rapport["illisibles"]

    etrangers = [e for e in ecarts if e["artiste_etranger"]]
    homonymes = [e for e in ecarts if e.get("artiste_homonyme")]
    print(f"\n{'─' * 78}")
    print(f"Vérifiés : {rapport['verifies']}   ·   illisibles : {illisibles}")
    print(
        f"Écarts : {len(ecarts)}   ·   dont ARTISTE ÉTRANGER : {len(etrangers)}"
        f"   ·   dont HOMONYME : {len(homonymes)}\n"
    )
    for e in ecarts:
        marque = "🚨" if e["artiste_etranger"] or e.get("artiste_homonyme") else "  "
        artistes = ", ".join(e["spotify"]["artists"])
        print(f"{marque} #{e['track_id']:<6} {e['artiste']} — « {e['titre']} »")
        print(f"         id {e['spotify_id']}" + ("" if e["principal"] else "  (édition)"))
        print(f"         Spotify sert : « {e['spotify']['name']} » — {artistes}")
        print(f"         → {e['motif']}\n")

    for h in rapport["homonymes"]:
        # ID d'artiste inconnu : seul le nombre de profils au même nom alerte.
        print(f"👤 {h['artiste']} — {len(h['uris'])} profils Spotify à ce nom :")
        for uri, titres in h["uris"].items():
            print(f"         spotify:artist:{uri}  ({len(titres)}) {', '.join(titres[:5])}")
        print()

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(ecarts, f, ensure_ascii=False, indent=2)
        print(f"📄 Écarts écrits dans {args.json}")

    if ecarts:
        print("🚨 = aucun artiste attendu chez Spotify : l'ID désigne un AUTRE morceau.")
        print("Les autres écarts demandent un œil — un titre écrit autrement, une")
        print("version live, un featuring noté d'un seul côté n'est pas une erreur.")
        print("Réparation : python scripts/repair_spotify_ids.py --dry-run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
