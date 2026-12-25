"""Les gardes des runs en fond (règle « Lots de runs en fond » de PROJET.md),
reprises de `scripts/lot_runs.py` pour le superviseur.

Depuis le premier essai réel du superviseur (2026-12-18), `lot_runs.py` n'a plus
d'exécuteur : il met son lot en file et le superviseur le sert (`tests/test_lot_runs.py`
garde ces fonctions et le lot de bout en bout).

- code FIGÉ : worktree détaché au commit courant, `data/` en jonction, `.env` copié ;
- chien de garde : DÉLAI d'un run, GEL quand ni son journal, ni la base, ni le brut
  ne bougent plus ;
- un seul ÉCRIVAIN : un autre processus Python du projet qui tient la base ;
- runs CIBLÉS : une étape ciblable sur l'artiste entier est refusée à la mise en file ;
- verdicts à jour : `rematerialiser.py` à blanc ne doit rien changer ;
- base SAUVEGARDÉE avant le premier run qui écrit ;
- anti-veille (Windows).
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta
from pathlib import Path

import psutil

#: Ce qui, dans la ligne de commande d'un processus, en fait un écrivain de la base.
ECRIVAINS = ("src.cli", "src.main", "src.gui_qt", "src/main.py", "src\\main.py")

FIGE, DELAI = "figé", "délai"

#: Secondes accordées à un défi Cloudflare en fenêtre visible (personne devant).
FENETRE_VISIBLE_MAX_S = 180

#: Étapes qui savent se limiter à des fiches : un rattrapage est CIBLÉ.
ETAPES_CIBLABLES = frozenset({"identite", "credits", "enrich", "streams"})
MARQUE_ARTISTE_ENTIER = "--artiste-entier"
OPTIONS_CIBLEES = frozenset({"--fiches", "--albums-seuls"})

#: Où le code figé est fabriqué (sous `.claude/`, ignoré par git).
DOSSIER_FIGES = Path(".claude") / "worktrees"

#: Secondes laissées à un arbre tué pour disparaître.
ATTENTE_MORTS_S = 120

#: Le fichier qui arrête un lot (ou une session du superviseur) entre deux runs.
FICHIER_ARRET = "ARRET"


#: Une ligne « FIN » d'un run mené au bout, dans un `lot.log`.
_FIN_COMPLETE = re.compile(
    r"=== (?P<le>\d{4}-\d\d-\d\d \d\d:\d\d):\d\d FIN \((?:ok|code 4), [^)]*\) : (?P<run>.*)$"
)
#: Un run plus ancien se relance sans qu'on le signale.
DEJA_PASSE_JOURS = 14


def _est_cible(args: Sequence[str]) -> bool:
    """PUR. Une option qui cible, `--fiches` portant au moins un ID : un lot généré
    avec une liste vide passait ce garde et visait l'artiste entier (2026-12-24)."""
    if "--fiches" in args:
        valeur = args[list(args).index("--fiches") + 1 :][:1]
        return bool(valeur) and any(c.isdigit() for c in valeur[0])
    return bool(OPTIONS_CIBLEES.intersection(args))


def run_non_cible(args: Sequence[str]) -> bool:
    """PUR. Étape ciblable lancée sur l'artiste entier, sans option qui cible
    ni la marque `--artiste-entier` (règle « Un run de rattrapage est CIBLÉ »)."""
    return bool(
        args
        and args[0] in ETAPES_CIBLABLES
        and not _est_cible(args)
        and MARQUE_ARTISTE_ENTIER not in args
    )


def lire_lot(texte: str) -> list[list[str]]:
    """PUR. Les runs d'un fichier de lot : une ligne = les arguments d'un run ;
    lignes vides et « # … » ignorées. Le BOM d'un fichier écrit par PowerShell est
    retiré : il faisait de la première ligne de commentaire un run (2026-11-24)."""
    runs = []
    for ligne in texte.lstrip("\ufeff").splitlines():
        ligne = ligne.strip()
        if ligne and not ligne.startswith("#"):
            runs.append(shlex.split(ligne, posix=True))
    return runs


def deja_passes(runs: list[list[str]], journaux: Path, depuis: datetime) -> list[str]:
    """Les lignes du lot qu'un lot précédent a déjà menées au bout (« ok », ou 4 :
    complet, audit en hausse) depuis `depuis`, avec la date de la dernière fois.
    Un avis, jamais un refus : relancer peut être voulu (« run dit manquant »
    alors qu'il avait tourné, H10 de la revue du 2026-12-22)."""
    voulues = {" ".join(run) for run in runs}
    vues: dict[str, str] = {}
    for journal in sorted(journaux.glob("*/lot.log")):
        if datetime.fromtimestamp(journal.stat().st_mtime) < depuis:
            continue
        for ligne in journal.read_text(encoding="utf-8", errors="replace").splitlines():
            m = _FIN_COMPLETE.match(ligne)
            if m and m["run"] in voulues and m["le"] >= f"{depuis:%Y-%m-%d %H:%M}":
                vues[m["run"]] = max(m["le"], vues.get(m["run"], ""))
    return [f"{le} : {run}" for run, le in sorted(vues.items(), key=lambda v: v[1])]


def avis_deja_passes(
    runs: list[list[str]], journaux: Path, maintenant: datetime | None = None
) -> list[str]:
    """Les lignes à montrer avant de mettre un lot en file, vide si rien n'est refait."""
    depuis = (maintenant or datetime.now()) - timedelta(days=DEJA_PASSE_JOURS)
    faits = deja_passes(runs, journaux, depuis)
    if not faits:
        return []
    entete = f"⚠ {len(faits)} run(s) déjà mené(s) au bout depuis {DEJA_PASSE_JOURS} jours :"
    return [entete, *(f"  {ligne}" for ligne in faits)]


def arret_demande(fichier: Path, runs: list[list[str]], n: int) -> str | None:
    """La raison d'arrêter avant le run `n` (à partir de 1) de `runs`, None pour
    continuer. Vide : arrêt ; une ligne de `runs` : la dernière lancée ; illisible
    ou hors de `runs` : arrêt aussi (un arrêt se rattrape, un run de trop non)."""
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


def avertissement_navigateur() -> str | None:
    """Chromium de patchright en retard sur le Chrome installé (dit au départ)."""
    from src.utils.versions_navigateur import avertissement_navigateur as avertir

    return avertir()


def sans_marque(args: Sequence[str]) -> list[str]:
    """PUR. Les arguments à passer à `src.cli` : sans la marque de lot."""
    return [a for a in args if a != MARQUE_ARTISTE_ENTIER]


def nom_de_journal(n: int, args: Sequence[str]) -> str:
    """PUR. « run_0003_credits_Kanye_West.txt » : lisible, sans caractère interdit."""
    brut = "_".join(args)[:60]
    return f"run_{n:04d}_" + "".join(c if c.isalnum() or c in "._-" else "_" for c in brut) + ".txt"


#: Un bloc de compte rendu finit à la première ligne vide.
_BILAN = re.compile(r"^──── .+ ────\n(?:.*\S.*\n?)*", re.M)


def sources_muettes_du_run(journal: Path) -> list[str]:
    """Les lignes « 🔇 Source muette : … » du journal d'un run, sans doublon."""
    try:
        texte = journal.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return list(dict.fromkeys(re.findall(r"🔇 Source muette[^\x1b\r\n]+", texte)))


def bilans_du_run(journal: str | None) -> str:
    """Les comptes rendus (« ──── étape ──── », `cli._imprimer_bilan`) du journal d'un
    run, pour l'app : le run est un autre processus, son bilan n'est que là."""
    if not journal:
        return ""
    try:
        texte = Path(journal).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n\n".join(m.strip() for m in _BILAN.findall(texte))


def verdict(
    maintenant: float, debut: float, derniere_activite: float, delai_s: float, gel_s: float
) -> str | None:
    """PUR. `DELAI` si le run dure trop, `FIGE` si plus rien ne bouge, sinon None."""
    if maintenant - debut > delai_s:
        return DELAI
    if maintenant - max(debut, derniere_activite) > gel_s:
        return FIGE
    return None


def est_python(cmdline: Sequence[str]) -> bool:
    """PUR. Seul un interpréteur Python peut tenir la base (un shell qui CITE
    « src.cli » n'est pas un écrivain, 2026-10-29)."""
    if not cmdline:
        return False
    exe = cmdline[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    return exe.startswith("python") or exe in ("py", "py.exe", "pythonw.exe")


def autres_ecrivains(processus: Iterable[tuple[int, str]], exclus: set[int]) -> list[int]:
    """PUR. Les PID (hors `exclus`) dont la ligne de commande en fait un écrivain.
    `taches …` n'en est pas un : le superviseur et ses clients ne parlent qu'à
    `taches.db` (un `taches liste` retardait la file, 2026-12-24)."""
    return [
        pid
        for pid, cmd in processus
        if pid not in exclus
        and "lot_runs" not in cmd
        and "src.cli taches" not in cmd
        and (any(e in cmd for e in ECRIVAINS) or _script_qui_ecrit(cmd))
    ]


def decrire(processus: Iterable[tuple[int, str]], pids: Iterable[int]) -> str:
    """PUR. Ce que lancent ces processus, pour l'humain : « streams Laylow (PID 12) ».
    Le lanceur du venv et le vrai Python, même commande, ne font qu'un."""
    voulus = set(pids)
    vus: dict[str, int] = {}
    for pid, cmd in processus:
        if pid in voulus:
            m = re.search(r"src\.cli (.+)|(src\.\w+|[^\\/\s]+\.py\b.*)", cmd)
            quoi = (m[1] or m[2]) if m else cmd
            vus.setdefault(quoi if len(quoi) <= 60 else quoi[:59] + "…", pid)
    return ", ".join(f"{quoi} (PID {pid})" for quoi, pid in vus.items())


def _script_qui_ecrit(cmd: str) -> bool:
    """PUR. Une réparation (`python …\\passe_correcteur.py --apply`) écrit la base autant
    qu'un run. La synchro des publications ne fait que la lire."""
    return ".py" in cmd and "--apply" in cmd.split() and "synchro_publications" not in cmd


def lanceurs(pid: int) -> set[int]:
    """Les PID des LANCEURS de ce processus : sous Windows, le `python.exe` d'un venv
    ouvre le vrai Python avec la même commande et l'attend. Sans eux, l'app lancée
    depuis un terminal se prenait elle-même pour un autre écrivain (2026-12-22)."""
    vus: set[int] = set()
    try:
        p = psutil.Process(pid)
        commande = p.cmdline()
        while (parent := p.parent()) is not None and parent.pid not in vus:
            if not meme_commande(parent.cmdline(), commande):
                break
            vus.add(parent.pid)
            p = parent
    except psutil.Error:
        pass
    return vus


def descendants(pid: int) -> set[int]:
    """Les PID de l'arbre lancé par `pid`, lui compris. Un run EST deux processus
    (le `python.exe` du venv et le vrai Python, même commande) : pendant une MàJ des
    certifs, le second passait pour un autre écrivain et bloquait la file."""
    try:
        return {pid, *(p.pid for p in psutil.Process(pid).children(recursive=True))}
    except psutil.Error:
        return {pid}


def meme_commande(parent: Sequence[str], enfant: Sequence[str]) -> bool:
    """PUR. Deux Python aux mêmes arguments : le parent n'est que le lanceur."""
    return est_python(parent) and est_python(enfant) and list(parent[1:]) == list(enfant[1:])


def processus_python() -> list[tuple[int, str]]:
    vus = []
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmdline = p.info["cmdline"] or []
            if est_python(cmdline):
                vus.append((p.info["pid"], " ".join(cmdline)))
        except (psutil.Error, TypeError):
            continue
    return vus


def derniere_activite(chemins: Iterable[Path]) -> float:
    """La date de modification la plus récente parmi `chemins` (0 si aucun)."""
    dates = []
    for p in chemins:
        try:
            dates.append(p.stat().st_mtime)
        except OSError:
            continue
    return max(dates, default=0.0)


def a_surveiller(data: Path, journal: Path) -> list[Path]:
    """Le journal du run, la base et le brut (avec leurs -wal / -shm)."""
    return [journal, *data.glob("music_credits.db*"), *(data / "brut").glob("*.db*")]


def tuer_arbre(pid: int) -> set[int]:
    """Le processus et tout ce qu'il a lancé (navigateurs, pilote patchright).
    Rend les PID tués : un processus bloqué dans une écriture disque ne meurt
    qu'au retour de l'écriture, et ne doit pas passer pour un AUTRE écrivain."""
    try:
        parent = psutil.Process(pid)
        enfants = parent.children(recursive=True)
    except psutil.Error:
        return {pid}
    for p in [*enfants, parent]:
        try:
            p.kill()
        except psutil.Error:
            continue
    psutil.wait_procs([*enfants, parent], timeout=ATTENTE_MORTS_S)
    return {pid, *(p.pid for p in enfants)}


def vivant(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        return psutil.Process(pid).is_running()
    except psutil.Error:
        return False


# ── code figé ──
def _git(depot: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=depot, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


def _creer_jonction(cible: Path, lien: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(cible), str(lien))
    else:
        lien.symlink_to(cible, target_is_directory=True)


def est_un_lien(chemin: Path) -> bool:
    """Jonction Windows ou lien symbolique : le retirer ne touche pas sa cible."""
    return chemin.is_symlink() or os.path.isjunction(chemin)


def figer_le_code(racine: Path, nom: str) -> tuple[Path, str]:
    """Worktree DÉTACHÉ au commit courant de `racine`, `data/` en jonction vers
    celui du dépôt, `.env` du dépôt. Rend (dossier, commit)."""
    dossier = racine / DOSSIER_FIGES / nom
    _git(racine, "worktree", "add", "--detach", str(dossier), "HEAD")
    data = dossier / "data"
    if data.exists() and not est_un_lien(data):
        shutil.rmtree(data)  # la copie des fichiers suivis : un vrai dossier, neuf
    _creer_jonction(racine / "data", data)
    if (racine / ".env").exists():
        shutil.copy2(racine / ".env", dossier / ".env")
    return dossier, _git(dossier, "rev-parse", "HEAD")


def retirer_le_code_fige(racine: Path, dossier: Path) -> str | None:
    """La jonction D'ABORD, puis le worktree : un retrait récursif qui suivrait la
    jonction viderait le vrai `data/`. Rend None, ou pourquoi le worktree reste."""
    data = dossier / "data"
    if est_un_lien(data):
        if data.is_symlink():
            data.unlink()
        else:
            os.rmdir(data)  # sur une jonction : retire le lien, jamais la cible
    if os.path.lexists(data) and data.resolve() == (racine / "data").resolve():
        return f"{data} mène encore au data du dépôt : worktree gardé, à retirer à la main"
    try:
        _git(racine, "worktree", "remove", "--force", str(dossier))
    except (subprocess.CalledProcessError, OSError) as exc:
        return f"worktree {dossier} non retiré ({exc})"
    return None


#: Le nom que le superviseur donne au code figé d'une session.
_NOM_DE_FIGE = re.compile(r"lot-\d{8}_\d{6}")


def retirer_les_figes_abandonnes(racine: Path) -> list[str]:
    """Les codes figés de sessions tuées avant leur retrait (panne, redémarrage) : leur
    jonction mène au vrai `data/`, qu'un effacement à la main emporterait (revue du
    2026-12-25, R8). Appelé quand aucune autre session ne tourne ; un dossier non
    retiré est rendu en clair. Rend ce qui a été fait, une ligne par dossier."""
    dits = []
    for dossier in sorted((racine / DOSSIER_FIGES).glob("lot-*")):
        if not _NOM_DE_FIGE.fullmatch(dossier.name) or not dossier.is_dir():
            continue
        reste = retirer_le_code_fige(racine, dossier)
        dits.append(reste or f"{dossier.name} retiré")
    return dits


def modifications_hors_du_fige(racine: Path) -> list[str]:
    """Les fichiers suivis modifiés et non commités : absents du code figé."""
    sortie = _git(racine, "status", "--porcelain", "--untracked-files=no")
    return [ligne.split(maxsplit=1)[1] for ligne in sortie.splitlines() if ligne.strip()]


def refus_du_code(code: Path, racine: Path) -> str | None:
    """Pourquoi `code` ne peut pas lancer de run : son `data` doit être celui du
    dépôt, et il lui faut le `.env` du dépôt."""
    if (code / "data").resolve() != (racine / "data").resolve():
        return f"{code / 'data'} n'est pas {racine / 'data'} : les runs tourneraient sur une autre base."
    if (racine / ".env").exists() and not (code / ".env").exists():
        return f"{code / '.env'} manque : copier celui du dépôt."
    return None


def environnement_du_code(code: Path) -> dict[str, str]:
    """L'environnement qui fait importer le `src` de `code` à TOUT processus du lot.

    `python -m src.cli` prend le dossier courant, mais `python <script>.py` met en
    tête celui du SCRIPT : `import src` tombait alors sur le dépôt principal,
    installé en `-e`. Un lot « figé » lançait ainsi le contrôle des verdicts et les
    mises à jour de certifs avec le code vivant (revue du 2026-12-22, H1)."""
    chemins = [str(code.resolve()), os.environ.get("PYTHONPATH", "")]
    return {**os.environ, "PYTHONPATH": os.pathsep.join(c for c in chemins if c)}


# ── sauvegarde ──
SAUVEGARDE_D_AVANT_LOT = "before_lot"


def sauvegarder_avant_lot(racine: Path, recente_s: float = 0.0) -> str | None:
    """Sauvegarde la base avant le premier run qui écrit : `identite` fusionne des
    fiches sans copie à elle (2026-12-22). Rend le nom de la copie ; None s'il n'y a
    rien à protéger, ou si une copie d'avant lot a moins de `recente_s` secondes.
    Lève `SauvegardeImpossible`."""
    from src.utils.database_backup import (
        DatabaseBackupManager,
        fichiers_de_sauvegarde,
        operation_de,
    )

    sauvegardes = DatabaseBackupManager(str(racine / "data" / "music_credits.db"))
    if recente_s:
        derniere = derniere_activite(
            f
            for f in fichiers_de_sauvegarde(Path(sauvegardes.backup_dir))
            if operation_de(f.name) == SAUVEGARDE_D_AVANT_LOT
        )
        if time.time() - derniere < recente_s:
            return None
    copie = sauvegardes.create_backup(SAUVEGARDE_D_AVANT_LOT)
    return copie.name if copie else None


# ── verdicts à jour ──
_CHANGEMENTS = re.compile(r"^(\d+) fiche\(s\) changent", re.M)


def fiches_a_rematerialiser(sortie: str) -> int | None:
    m = _CHANGEMENTS.search(sortie or "")
    return int(m.group(1)) if m else None


class ControleInterrompu(Exception):
    """On ferme pendant le contrôle : il est tué, rien n'est jugé."""


def lancer_interruptible(
    cmd: Sequence[str], *, cwd: Path, env: dict[str, str], interrompre: Callable[[], bool]
) -> subprocess.CompletedProcess:
    """`subprocess.run` qui se laisse interrompre : `interrompre()` vrai, l'arbre
    du processus est tué (le python.exe du venv n'est que le lanceur)."""
    with tempfile.TemporaryFile() as sortie:
        proc = subprocess.Popen(
            list(cmd), cwd=cwd, env=env, stdout=sortie, stderr=subprocess.DEVNULL
        )
        while True:
            try:
                code = proc.wait(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if interrompre():
                    tuer_arbre(proc.pid)
                    proc.wait()
                    raise ControleInterrompu from None
        sortie.seek(0)
        texte = sortie.read().decode("utf-8", errors="replace")
    return subprocess.CompletedProcess(list(cmd), code, stdout=texte)


def controler_verdicts(
    code: Path,
    artistes: Sequence[str] | None = None,
    interrompre: Callable[[], bool] = lambda: False,
    lancer: Callable[..., subprocess.CompletedProcess] = lancer_interruptible,
) -> str | None:
    """Raison de ne rien lancer, ou None : `rematerialiser.py` à blanc, avec le
    code des runs, ne doit rien changer. Un contrôle illisible refuse aussi.
    `artistes` : leurs seules fiches, celles que l'audit de fin de run jugera
    (quelques secondes au lieu de 8 à 10 min) ; None = toute la base.
    `interrompre` : demandé en route, le contrôle est tué (`ControleInterrompu`)."""
    choix = [x for nom in artistes or () for x in ("--artiste", nom)]
    fini = lancer(
        [sys.executable, "scripts/rematerialiser.py", *choix],
        cwd=code,
        env=environnement_du_code(code),
        interrompre=interrompre,
    )
    n = fiches_a_rematerialiser(fini.stdout)
    if n is None:
        return f"contrôle des verdicts impossible (code {fini.returncode}) : {fini.stdout[-300:]}"
    if n:
        ligne = _CHANGEMENTS.search(fini.stdout)
        detail = fini.stdout[ligne.start() :].splitlines()[0]
        return (
            f"{detail} — une règle de verdict n'a pas été rematérialisée : "
            "python scripts/rematerialiser.py --apply, ou --sans-verdicts"
        )
    return None


def anti_veille(actif: bool) -> None:
    """Windows : interdit la mise en veille (pas l'écran) tant que `actif`."""
    if sys.platform != "win32":
        return
    import ctypes

    es_continuous, es_system_required = 0x80000000, 0x00000001
    etat = es_continuous | (es_system_required if actif else 0)
    ctypes.windll.kernel32.SetThreadExecutionState(etat)
