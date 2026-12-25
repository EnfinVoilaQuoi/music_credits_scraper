"""Lance un LOT de runs CLI les uns après les autres, avec les protections que
la règle « Lots de runs en fond » de PROJET.md exige (2026-10-21 : un run figé
à 03:49, le PC en veille à 04:09, 10 h perdues — un run figé n'envoie jamais de
fin de tâche, personne ne le voit).

    python scripts/lot_runs.py lot.txt
    python scripts/lot_runs.py lot.txt --delai 120 --gel 20

`lot.txt` : un run par ligne, les arguments de `python -m src.cli`
(« credits "Kanye West" », « streams Booba --no-kworb ») ; lignes vides et
« # … » ignorées.

Depuis le gestionnaire de tâches (plan du 2026-12-18), le lot n'a plus d'exécuteur
à lui : ses lignes vont en file dans `data/taches.db` (groupe « <lot>-<date> ») et
le SUPERVISEUR (`src/taches/superviseur.py`) les sert jusqu'à vider la file —
`python -m src.cli taches liste` les montre, `taches arreter` / `taches annuler`
agissent dessus. Si un superviseur tourne déjà (GUI, `taches servir`), le lot est
seulement mis dans sa file. La file est servie EN ENTIER : une tâche déjà en
attente part aussi. La fin de run (export des décisions, sauvegarde du brut,
copie hors disque) se fait UNE fois, après le dernier run.

Protections, d'office :
- **code figé** : le lot tourne sur un worktree détaché au commit courant, fabriqué
  au départ (`.claude/worktrees/lot-<date>`, `data/` en jonction, `.env` copié) et
  retiré à la fin, jonction d'abord. Une fusion pendant le lot ne le touche plus
  (2026-11-11, Aketo). Ce qui n'est pas commité n'y est pas : le lot le dit.
  `--code .` lance le code vivant du dépôt, `--code <dossier>` un autre code ;
- **délai** par run (`--delai`, minutes) : au-delà, l'arbre du run est tué ;
- **gel** (`--gel`, minutes) : si ni le journal du run, ni la base
  (`data/music_credits.db*`), ni le brut (`data/brut/*.db*`) n'ont bougé depuis
  ce temps, le run est déclaré FIGÉ et tué — un run qui lit bien n'écrit rien
  dans son journal, la discographie écrit dans le brut : il faut les trois ;
- **anti-veille** (Windows) : le PC ne se met pas en veille tant qu'un run tourne ;
- **défi Cloudflare** : la fenêtre visible n'attend que 3 min (`FENETRE_VISIBLE_MAX_S`),
  la page reste en échec pour le prochain passage et le run continue ;
- **un seul écrivain** : le lot ne démarre pas si un autre processus du projet
  tient la base (`src.cli`, l'app) ; pendant le lot, un run qui écrit attend
  qu'elle se libère ;
- **bonne base** : `--code` est refusé si son `data` n'est pas celui du dépôt
  (un worktree neuf a son propre dossier `data/`, sans la base) ou s'il n'a pas
  de `.env` alors que le dépôt en a un.

Arrêter un lot : Ctrl-C (fermer après le run en cours ; deux fois : arrêt propre ;
trois : sortie brute), ou créer `ARRET` dans son dossier de journaux, relu à chaque
tour. Vide : arrêt avant le prochain run, celui en cours va au bout. Avec une ligne
du lot (« certifs search Sheldon ») : cette ligne est la dernière lancée. Un
fichier illisible, ou une ligne qui n'est pas dans le lot, arrête aussi : un arrêt
se rattrape, un run de trop non. Les lignes non lancées du lot sont ANNULÉES
(visibles dans `taches liste --toutes`).

Journal du lot : `data/logs/lots/<date>/lot.log` (DÉBUT / FIN / FIGÉ / DÉLAI, et
sous FIN les sources « 🔇 » qui n'ont répondu à aucun appel du run, 2026-12-15),
la sortie de chaque run à côté. Codes : 0 tout est passé, 1 au moins un run en
échec, figé ou hors délai, 2 code refusé ou impossible à figer, ou base impossible à
sauvegarder (`before_lot`, avant le premier run : l'étape identité fusionne des fiches
sans copie à elle, 2026-12-22), 3 un autre écrivain occupe la base,
4 des colonnes dérivées ne suivent plus le code, 5 une étape `identite`, `credits`,
`enrich` ou `streams` sur l'artiste entier sans `--fiches` (2026-11-14 : un lot de
rattrapage est CIBLÉ ; `--artiste-entier` sur la ligne quand c'est voulu).

Verdicts à jour (2026-11-12) : avant le premier run, `scripts/rematerialiser.py` À
BLANC sur les fiches des artistes du lot (celles que jugera l'audit de fin de
run ; toute la base si un run n'a pas d'artiste), avec le code du lot. Si des fiches changeraient, une
règle de verdict a été fusionnée sans être rematérialisée : le lot est REFUSÉ
(code 4), sinon chaque run qui relit une de ces fiches ferait monter
`colonne_verdict` (LD2, 2026-11-11 : +16 sur 8 artistes, découverts au fil du
lot). Rematérialiser d'abord (`--apply`), ou `--sans-verdicts` pour passer outre.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

import psutil

from src.taches.client import mettre_en_file, servir_au_premier_plan
from src.taches.gardes import (
    MARQUE_ARTISTE_ENTIER,
    autres_ecrivains,
    avis_deja_passes,
    decrire,
    lire_lot,
    run_non_cible,
)
from src.taches.modele import Etat, Origine
from src.taches.stockage import Stockage
from src.taches.superviseur import (
    Dependances,
    Reglages,
    Superviseur,
    SuperviseurDejaLance,
    Verrou,
)

RACINE = Path(__file__).resolve().parent.parent

DELAI_MIN = 120
GEL_MIN = 20


def runs_non_cibles(runs: list[list[str]]) -> list[str]:
    """PUR. Les lignes d'une étape ciblable lancée sur l'artiste entier sans
    option qui cible (`--fiches`, `--albums-seuls`) ni la marque
    `--artiste-entier`."""
    return [" ".join(run) for run in runs if run_non_cible(run)]


def code_du_lot(stockage: Stockage, groupe: str) -> int:
    """0 si toutes les lignes du lot ont rendu 0, sinon 1 (comme l'ancien
    exécuteur : un code de sortie non nul, « en hausse » compris, est un échec)."""
    taches = [t for t in stockage.lister() if t.groupe == groupe]
    return 0 if all(t.etat is Etat.OK for t in taches) else 1


def annuler_le_reste(stockage: Stockage, groupe: str) -> int:
    """Les lignes du lot restées en file (arrêt demandé) : annulées, pas laissées
    à un prochain superviseur qui les lancerait sans qu'on l'ait voulu."""
    reste = [t for t in stockage.lister([Etat.EN_ATTENTE]) if t.groupe == groupe]
    for t in reste:
        stockage.changer_etat(t.id, Etat.ANNULEE)
    return len(reste)


def main(
    argv: list[str] | None = None,
    *,
    dep: Dependances | None = None,
    intervalle_s: float = 2.0,
) -> int:
    """`dep` et `intervalle_s` : points d'injection des tests."""
    dep = dep or Dependances()
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("lot", type=Path, help="fichier de lot (un run par ligne)")
    parser.add_argument(
        "--code",
        type=Path,
        help="dossier du code à lancer (défaut : un worktree figé au commit courant, "
        "fabriqué puis retiré par le lot ; « --code . » = le code vivant du dépôt)",
    )
    parser.add_argument("--delai", type=float, default=DELAI_MIN, help="minutes max par run")
    parser.add_argument("--gel", type=float, default=GEL_MIN, help="minutes sans activité = figé")
    parser.add_argument(
        "--sortie", type=Path, help="dossier des journaux (défaut data/logs/lots/<date>)"
    )
    parser.add_argument(
        "--arreter-si-fige", action="store_true", help="arrêter le lot au premier run figé"
    )
    parser.add_argument(
        "--sans-verdicts",
        action="store_true",
        help="ne pas vérifier que les colonnes dérivées suivent le code (rematerialiser à blanc)",
    )
    args = parser.parse_args(argv)
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    runs = lire_lot(args.lot.read_text(encoding="utf-8"))
    if not runs:
        print(f"Aucun run dans {args.lot}")
        return 1
    entiers = runs_non_cibles(runs)
    if entiers:
        print(
            "Lot refusé : étape(s) sur l'artiste entier, sans --fiches "
            f"(ajouter {MARQUE_ARTISTE_ENTIER} si c'est voulu) :"
        )
        for ligne in entiers:
            print(f"  {ligne}")
        return 5
    for ligne in avis_deja_passes(runs, RACINE / "data" / "logs" / "lots"):
        print(ligne)
    stockage = Stockage(RACINE / "data" / "taches.db")
    groupe = f"{args.lot.stem}-{datetime.now():%Y%m%d_%H%M%S}"

    def en_file() -> None:
        for run in runs:
            mettre_en_file(stockage, run, groupe=groupe, origine=Origine.LOT)

    verrou = Verrou(stockage.chemin)
    try:
        verrou.prendre()
    except SuperviseurDejaLance as e:
        en_file()
        print(
            f"Un superviseur tourne déjà ({e}) : le lot est dans sa file (`taches liste`), rien "
            "n'est encore fait. Ses réglages valent, pas ceux de ce lot (--code, --delai, "
            "--sans-verdicts, --sortie, --arreter-si-fige)."
        )
        return 0
    processus = dep.processus()
    autres = autres_ecrivains(processus, {psutil.Process().pid})
    if autres:
        verrou.rendre()
        print(f"Lot refusé : un autre écrivain tient la base : {decrire(processus, autres)}")
        return 3
    en_file()
    reglages = Reglages(
        racine=RACINE,
        delai_s=args.delai * 60,
        gel_s=args.gel * 60,
        code=args.code,
        sortie=args.sortie,
        arreter_si_fige=args.arreter_si_fige,
        controler_verdicts=not args.sans_verdicts,
        intervalle_s=intervalle_s,
    )
    sup = Superviseur(stockage, reglages, dep)
    refus = servir_au_premier_plan(sup, verrou, jusqu_a_vide=True)
    annulees = annuler_le_reste(stockage, groupe)
    if annulees:
        print(f"{annulees} ligne(s) du lot non lancée(s), annulée(s)")
    return refus or code_du_lot(stockage, groupe)


if __name__ == "__main__":
    sys.exit(main())
