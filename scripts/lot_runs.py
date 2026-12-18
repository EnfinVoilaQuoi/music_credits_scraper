"""Lance un LOT de runs CLI les uns après les autres, avec les protections que
la règle « Lots de runs en fond » de PROJET.md exige (2026-10-21 : un run figé
à 03:49, le PC en veille à 04:09, 10 h perdues — un run figé n'envoie jamais de
fin de tâche, personne ne le voit).

    python scripts/lot_runs.py lot.txt
    python scripts/lot_runs.py lot.txt --delai 120 --gel 20

`lot.txt` : un run par ligne, les arguments de `python -m src.cli`
(« credits "Kanye West" », « streams Booba --no-kworb ») ; lignes vides et
« # … » ignorées.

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
- **anti-veille** (Windows) : le PC ne se met pas en veille tant que le lot tourne ;
- **défi Cloudflare** : la fenêtre visible n'attend que 3 min (`FENETRE_VISIBLE_MAX_S`),
  la page reste en échec pour le prochain passage et le run continue ;
- **un seul écrivain** : le lot ne démarre pas (et s'arrête entre deux runs) si
  un autre processus du projet tient la base (`src.cli`, l'app) ;
- **bonne base** : `--code` est refusé si son `data` n'est pas celui du dépôt
  (un worktree neuf a son propre dossier `data/`, sans la base) ou s'il n'a pas
  de `.env` alors que le dépôt en a un.

Arrêter un lot : créer `ARRET` dans son dossier de journaux, relu avant chaque
run. Vide : arrêt avant le prochain run, celui en cours va au bout. Avec une ligne
du lot (« certifs search Sheldon ») : cette ligne est la dernière lancée. Un
fichier illisible, ou une ligne qui n'est pas dans le lot, arrête aussi : un arrêt
se rattrape, un run de trop non.

Journal du lot : `data/logs/lots/<date>/lot.log` (DÉBUT / FIN / FIGÉ / DÉLAI, et
sous FIN les sources « 🔇 » qui n'ont répondu à aucun appel du run, 2026-12-15),
la sortie de chaque run à côté. Codes : 0 tout est passé, 1 au moins un run en
échec, figé ou hors délai, 2 code refusé ou impossible à figer, 3 un autre écrivain occupe la base,
4 des colonnes dérivées ne suivent plus le code, 5 une étape `identite`, `credits`,
`enrich` ou `streams` sur l'artiste entier sans `--fiches` (2026-11-14 : un lot de
rattrapage est CIBLÉ ; `--artiste-entier` sur la ligne quand c'est voulu).

Verdicts à jour (2026-11-12) : avant le premier run, `scripts/rematerialiser.py` À
BLANC sur toute la base, avec le code du lot. Si des fiches changeraient, une
règle de verdict a été fusionnée sans être rematérialisée : le lot est REFUSÉ
(code 4), sinon chaque run qui relit une de ces fiches ferait monter
`colonne_verdict` (LD2, 2026-11-11 : +16 sur 8 artistes, découverts au fil du
lot). Rematérialiser d'abord (`--apply`), ou `--sans-verdicts` pour passer outre.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import psutil

# Les gardes vivent dans `src/taches/gardes.py`, partagées avec le superviseur du
# gestionnaire de tâches (plan du 2026-12-18) ; leurs noms restent ici.
from src.taches.gardes import (  # noqa: E402,F401
    _CHANGEMENTS,
    ATTENTE_MORTS_S,
    DELAI,
    DOSSIER_FIGES,
    ETAPES_CIBLABLES,
    FENETRE_VISIBLE_MAX_S,
    FIGE,
    MARQUE_ARTISTE_ENTIER,
    OPTIONS_CIBLEES,
    _creer_jonction,
    _git,
    a_surveiller,
    autres_ecrivains,
    controler_verdicts,
    derniere_activite,
    est_python,
    est_un_lien,
    fiches_a_rematerialiser,
    figer_le_code,
    lire_lot,
    modifications_hors_du_fige,
    refus_du_code,
    retirer_le_code_fige,
    run_non_cible,
    sans_marque,
    sources_muettes_du_run,
    verdict,
)
from src.taches.gardes import anti_veille as _anti_veille  # noqa: E402
from src.taches.gardes import processus_python as _processus  # noqa: E402
from src.utils.versions_navigateur import avertissement_navigateur

RACINE = Path(__file__).resolve().parent.parent

#: Minutes par défaut (règle du 2026-10-21).
DELAI_MIN = 120
GEL_MIN = 20
#: Secondes entre deux regards sur le run.
INTERVALLE_S = 30


#: Dans le dossier de journaux du lot : sa présence demande l'arrêt.
FICHIER_ARRET = "ARRET"


def runs_non_cibles(runs: list[list[str]]) -> list[str]:
    """PUR. Les lignes d'une étape ciblable lancée sur l'artiste entier sans
    option qui cible (`--fiches`, `--albums-seuls`) ni la marque
    `--artiste-entier`."""
    return [" ".join(run) for run in runs if run_non_cible(run)]


def nom_de_journal(n: int, args: list[str]) -> str:
    """PUR. « run_03_credits_Kanye_West.txt » : lisible, sans caractère interdit."""
    brut = "_".join(args)[:60]
    return f"run_{n:02d}_" + "".join(c if c.isalnum() or c in "._-" else "_" for c in brut) + ".txt"


def arret_demande(fichier: Path, runs: list[list[str]], n: int) -> str | None:
    """La raison d'arrêter avant le run `n` (à partir de 1), None pour continuer."""
    try:
        lignes = lire_lot(fichier.read_bytes().decode("utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return f"fichier d'arrêt illisible ({exc})"
    if not lignes:
        return "demandé"
    places = [i for i, run in enumerate(runs, start=1) if run == lignes[0]]
    libelle = " ".join(lignes[0])
    if not places:
        return f"demandé, mais « {libelle} » n'est pas dans le lot"
    return f"demandé après « {libelle} »" if n > max(places) else None


def tuer_arbre(proc: subprocess.Popen) -> set[int]:
    """Le run et tout ce qu'il a lancé (navigateurs, pilote patchright). Rend
    les PID tués : un processus bloqué dans une écriture disque (copie vers le
    disque externe calée, « streams Django » le 2026-10-30) ne meurt qu'au
    retour de l'écriture, et le lot le prenait pour un AUTRE écrivain."""
    try:
        parent = psutil.Process(proc.pid)
        enfants = parent.children(recursive=True)
    except psutil.Error:
        enfants = []
    for p in enfants:
        try:
            p.kill()
        except psutil.Error:
            continue
    proc.kill()
    proc.wait()
    psutil.wait_procs(enfants, timeout=ATTENTE_MORTS_S)
    return {proc.pid, *(p.pid for p in enfants)}


@dataclass
class Resultat:
    args: list[str]
    statut: str  # "ok", "code N", FIGE, DELAI
    duree_s: float


@dataclass
class Lot:
    resultats: list[Resultat] = field(default_factory=list)
    autre_ecrivain: list[int] = field(default_factory=list)

    @property
    def code(self) -> int:
        if self.autre_ecrivain:
            return 3
        return 0 if all(r.statut == "ok" for r in self.resultats) else 1


def executer_lot(
    runs: list[list[str]],
    *,
    sortie: Path,
    data: Path,
    code: Path,
    commande: Callable[[list[str]], list[str]],
    delai_s: float = DELAI_MIN * 60,
    gel_s: float = GEL_MIN * 60,
    intervalle_s: float = INTERVALLE_S,
    arreter_si_fige: bool = False,
    anti_veille: bool = True,
    processus: Callable[[], list[tuple[int, str]]] = _processus,
    ecrire: Callable[[str], None] = print,
    tuer: Callable[[subprocess.Popen], set[int]] = tuer_arbre,
    code_libelle: str | None = None,
    horloge: Callable[[], float] = time.time,
    activite: Callable[[Path], float] | None = None,
) -> Lot:
    """Les runs un par un, chacun surveillé (délai, gel). Un autre écrivain
    arrête le lot avant le run suivant ; un run figé ou hors délai est tué,
    et le lot continue (sauf `arreter_si_fige`).

    `horloge` et `activite` (dernière activité vue pour le journal d'un run :
    journal, base, brut) sont des points d'injection : les tests y jugent le gel
    sans dépendre de la charge de la machine (un run lent à démarrer passait pour
    figé, `test_un_run_fige_est_tue_et_le_lot_continue`, 2026-11)."""
    if activite is None:

        def activite(journal: Path) -> float:
            return derniere_activite(a_surveiller(data, journal))

    sortie.mkdir(parents=True, exist_ok=True)
    journal_lot = sortie / "lot.log"
    lot = Lot()
    tues: set[int] = set()  # nos runs tués : pas d'« autre écrivain » s'ils traînent

    def noter(texte: str) -> None:
        ligne = f"=== {datetime.now():%Y-%m-%d %H:%M:%S} {texte}"
        with journal_lot.open("a", encoding="utf-8") as f:
            f.write(ligne + "\n")
        ecrire(ligne)

    if code_libelle:
        noter(f"CODE : {code_libelle}")
    if anti_veille:
        _anti_veille(True)
    try:
        for n, args in enumerate(runs, start=1):
            raison = arret_demande(sortie / FICHIER_ARRET, runs, n)
            if raison:
                noter(f"ARRÊT : {raison} — {len(runs) - n + 1} run(s) non lancé(s)")
                break
            autres = autres_ecrivains(processus(), {psutil.Process().pid} | tues)
            if autres:
                lot.autre_ecrivain = autres
                noter(f"ARRÊT : un autre écrivain tient la base (PID {autres}) — lot arrêté")
                break
            libelle = " ".join(args)
            journal = sortie / nom_de_journal(n, args)
            noter(f"DÉBUT : {libelle}")
            debut = horloge()
            with journal.open("w", encoding="utf-8") as f:
                proc = subprocess.Popen(
                    commande(args),
                    cwd=code,
                    stdout=f,
                    stderr=subprocess.STDOUT,
                    env={"FENETRE_VISIBLE_MAX_S": str(FENETRE_VISIBLE_MAX_S), **os.environ},
                )
                statut = None
                while proc.poll() is None:
                    try:
                        # Rend la main dès la fin du run, sinon toutes les `intervalle_s`.
                        proc.wait(timeout=intervalle_s)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    statut = verdict(horloge(), debut, activite(journal), delai_s, gel_s)
                    if statut:
                        tues |= tuer(proc)
                        break
            duree = horloge() - debut
            if statut is None:
                statut = "ok" if proc.returncode == 0 else f"code {proc.returncode}"
            lot.resultats.append(Resultat(args, statut, duree))
            noter(f"FIN ({statut}, {duree / 60:.0f} min) : {libelle}")
            for ligne in sources_muettes_du_run(journal):
                noter(f"  {ligne}")
            if statut in (FIGE, DELAI) and arreter_si_fige:
                noter("ARRÊT : run figé ou hors délai (--arreter-si-fige)")
                break
    finally:
        if anti_veille:
            _anti_veille(False)
    noter(f"LOT TERMINÉ (code {lot.code})")
    return lot


def main() -> int:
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
    args = parser.parse_args()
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
    horodatage = f"{datetime.now():%Y%m%d_%H%M%S}"
    fige = None
    if args.code is None:
        try:
            hors = modifications_hors_du_fige(RACINE)
            fige, commit = figer_le_code(RACINE, f"lot-{horodatage}")
        except (subprocess.CalledProcessError, OSError) as exc:
            print(f"Lot refusé : impossible de figer le code ({exc})")
            return 2
        if hors:
            print(f"⚠ Non commité, absent du code figé : {', '.join(hors)}")
        code, libelle = fige, f"figé au commit {commit[:10]} ({fige})"
    else:
        code = args.code.resolve()
        libelle = "le code vivant du dépôt" if code == RACINE else str(code)
    try:
        refus = refus_du_code(code, RACINE)
        if refus:
            print(f"Lot refusé : {refus}")
            return 2
        # Un autre écrivain : le lot s'arrêtera avant son premier run (code 3) ;
        # le contrôle, qui écrit puis annule fiche par fiche, attendrait sa base.
        if not args.sans_verdicts and not autres_ecrivains(_processus(), {psutil.Process().pid}):
            print("Contrôle des verdicts (rematerialiser à blanc)…", flush=True)
            raison = controler_verdicts(code)
            if raison:
                print(f"Lot refusé : {raison}")
                return 4
        sortie = args.sortie or RACINE / "data" / "logs" / "lots" / horodatage
        print(f"Code : {libelle}", flush=True)
        navigateur = avertissement_navigateur()
        if navigateur:
            print(f"⚠ Navigateur : {navigateur}", flush=True)
        print(f"Pour arrêter ce lot : {sortie / FICHIER_ARRET}", flush=True)
        lot = executer_lot(
            runs,
            sortie=sortie,
            data=code / "data",
            code=code,
            commande=lambda a: [sys.executable, "-m", "src.cli", *sans_marque(a)],
            delai_s=args.delai * 60,
            gel_s=args.gel * 60,
            arreter_si_fige=args.arreter_si_fige,
            code_libelle=libelle,
        )
        return lot.code
    finally:
        if fige is not None:
            reste = retirer_le_code_fige(RACINE, fige)
            if reste:
                print(f"⚠ {reste}")


if __name__ == "__main__":
    sys.exit(main())
