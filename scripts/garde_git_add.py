"""Hook Claude Code (PreToolUse, Bash / PowerShell) : pas de `git add` d'un dossier.

Règle de travail « Git » (PROJET.md) : `git status` avant d'indexer, jamais
`git add <dossier>` — le travail d'une AUTRE session (ou d'un autre outil)
posé dans ce dossier partirait dans le commit. La règle était une « leçon
seule » ; elle a été enfreinte le 2026-10-19 (`git add tests/fixtures/cassettes/`,
`git add -A .`), sans dégât ce jour-là, d'où ce hook.

Refusé : un argument qui est un DOSSIER (`.`, `src/`, `tests/fixtures`), les
options qui indexent tout (`-A`, `--all`, `-u`, `--update`,
`--no-ignore-removal`, groupées comprises : `-Av`), les pathspecs magiques de la
racine (`:/`, `:(top)`) et un joker qui prend tout (`*`, `src/*`). `git stage` est
lu comme `git add` ; `git commit -a`, `-am` et `git commit <dossier>` sont
refusés de même (2026-12-23, H6 de la revue : tous passaient). Permis : des
fichiers nommés, un motif qui dit une sorte (`*.py`). Une commande
illisible (guillemets déséquilibrés) passe : le hook ne doit jamais bloquer
autre chose que ce qu'il sait lire.

Les NOTES partagées entre sessions (`est_une_note` : JOURNAL, CORRECTIFS…) ont
un contrôle de plus (2026-12-22, demande utilisateur) : nommer le fichier ne
suffit pas, une autre session peut y avoir écrit depuis la dernière lecture (un
commit a emporté l'entrée de journal d'une autre). Un `git add` ou un
`git commit … <note>` est refusé une première fois en MONTRANT les lignes qui
partiraient ; relancé tel quel, il passe si le fichier n'a pas bougé. Il se
lance seul : après une écriture ou un test dans la même commande, ce qui a été
montré ne serait plus ce qui part.

    {"tool_input": {"command": "git add -A"}, "cwd": "..."}  →  refus (JSON)
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

#: Options de `git add` qui indexent tout l'arbre.
_OPTIONS_GLOBALES = {"-A", "--all", "-u", "--update", "--no-ignore-removal"}
#: Options de `git add` suivies d'une valeur (à ne pas lire comme un chemin).
_OPTIONS_A_VALEUR = {"--chmod", "--pathspec-from-file"}
#: Options de `git` (avant la sous-commande) suivies d'une valeur.
_OPTIONS_GIT_A_VALEUR = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
#: Options COURTES groupables qui indexent tout : `git add -Av`, `git commit -am`.
_LETTRES_GLOBALES = {"add": "Au", "commit": "a"}
#: Options de `git commit` suivies d'une valeur.
_LETTRES_A_VALEUR_DE_COMMIT = "mFCct"
_OPTIONS_A_VALEUR_DE_COMMIT = {
    "--message",
    "--file",
    "--author",
    "--date",
    "--template",
    "--reuse-message",
    "--reedit-message",
    "--fixup",
    "--squash",
    "--trailer",
    "--cleanup",
    "--pathspec-from-file",
}
#: Lettres de `git commit` dont la valeur, collée, finit le groupe (`-uno`, `-Sclé`).
_LETTRES_A_VALEUR_COLLEE = "uS"
_AJOUTS = ("add", "stage")
_SEPARATEURS = {";", "&&", "||", "|", "&", "(", ")"}
_CHANGEMENTS_DE_DOSSIER = {"cd", "pushd", "set-location", "sl"}


#: Le corps d'un heredoc (message de commit, script) n'est pas du shell.
_HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n.*?(?:^[ \t]*\2[ \t]*$|\Z)", re.S | re.M)
#: Fichiers de notes que plusieurs sessions écrivent, où qu'ils soient.
_NOTES = {"JOURNAL.md", "CORRECTIFS.md", "WIP.md", "PROJET.md", "AUDIT.md", "HORS_AUDIT.md"}
#: Commandes qui peuvent précéder l'indexation d'une note sans rien écrire.
_SANS_ECRITURE = {"git", "git.exe", "export", "set", "echo", "printf", "true"}
_LIGNES_MONTREES, _LARGEUR = 60, 200


#: `*`, `src/*`, `src/**`, `*.*` : un joker qui ne dit pas quelle sorte de fichier.
_JOKER_TOTAL = re.compile(r"(^|[/\\])[*?]+(\.\*)?$")


def _joindre(dossier: str, chemin: str) -> str:
    """`os.path.join`, où « /c/Users » de Git Bash vaut « C:/Users » sous Windows
    (sinon le dossier est introuvable et rien n'est contrôlé)."""
    if os.name == "nt" and (m := re.match(r"^/([A-Za-z])(/|$)", chemin)):
        chemin = f"{m.group(1).upper()}:/{chemin[3:]}"
    return os.path.join(dossier, chemin)


def _segments(commande: str) -> list[list[str]]:
    """Les commandes simples d'un script shell, en jetons : une par ligne ou par
    séparateur. Le corps d'un heredoc est retiré, ce qui le suit est lu."""
    commande = _HEREDOC.sub(r"\3\n", commande)
    commande = re.sub(r"^[ \t]*#[^\n]*", "", commande, flags=re.M).replace("\\\n", " ")
    lexer = shlex.shlex(commande, posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    segments, courant = [], []
    for jeton in lexer:
        if jeton in _SEPARATEURS or set(jeton) <= set(";&|()\n"):
            if courant:
                segments.append(courant)
            courant = []
        else:
            courant.append(jeton)
    if courant:
        segments.append(courant)
    return segments


def _arguments_de_git(jetons: list[str], cwd: str, *voulues: str) -> tuple[list[str], str] | None:
    """Pour `git [-C d] <voulue> …` : (ses arguments, dossier où git tourne)."""
    if not jetons or os.path.basename(jetons[0]).lower() not in ("git", "git.exe"):
        return None
    i, ici = 1, cwd
    while i < len(jetons) and jetons[i].startswith("-"):
        if jetons[i] == "-C" and i + 1 < len(jetons):
            ici = _joindre(ici, jetons[i + 1])
        i += 2 if jetons[i] in _OPTIONS_GIT_A_VALEUR else 1
    if i >= len(jetons) or jetons[i] not in voulues:
        return None
    return jetons[i + 1 :], ici


def _sans_variables(jetons: list[str]) -> list[str]:
    """PUR. La commande sans ses affectations de tête (`GIT_EDITOR=true git …`)."""
    while jetons and re.match(r"^\w+=", jetons[0]):
        jetons = jetons[1:]
    return jetons


def _lire_arguments(arguments: list[str], sous_commande: str) -> tuple[str | None, list[str]]:
    """PUR. (la première option qui indexe tout l'arbre, les chemins nommés)."""
    commit = sous_commande == "commit"
    a_valeur = _OPTIONS_A_VALEUR_DE_COMMIT if commit else _OPTIONS_A_VALEUR
    globales = {"--all"} if commit else _OPTIONS_GLOBALES
    globale, chemins, sauter = None, [], False
    for n, arg in enumerate(arguments):
        if sauter:
            sauter = False
        elif arg == "--":
            return globale, chemins + arguments[n + 1 :]
        elif arg in globales:
            globale = globale or arg
        elif arg.startswith("--"):
            sauter = arg in a_valeur
        elif arg.startswith("-") and len(arg) > 1:
            for k, lettre in enumerate(arg[1:], start=1):
                if lettre in _LETTRES_GLOBALES[sous_commande]:
                    globale = globale or arg
                elif commit and lettre in _LETTRES_A_VALEUR_COLLEE:
                    break
                elif commit and lettre in _LETTRES_A_VALEUR_DE_COMMIT:
                    sauter = k == len(arg) - 1  # sinon la valeur est collée
                    break
        else:
            chemins.append(arg)
    return globale, chemins


def refus(commande: str, cwd: str) -> str | None:
    """PUR (hors `os.path.isdir`). Le motif du refus, ou None si la commande
    n'indexe aucun dossier."""
    try:
        segments = _segments(commande or "")
    except ValueError:
        return None
    ici = cwd
    for jetons in map(_sans_variables, segments):
        if not jetons:
            continue
        if jetons[0].lower() in _CHANGEMENTS_DE_DOSSIER and len(jetons) > 1:
            ici = _joindre(ici, jetons[-1])
            continue
        nom, trouve = "add", _arguments_de_git(jetons, ici, *_AJOUTS)
        if trouve is None:
            nom, trouve = "commit", _arguments_de_git(jetons, ici, "commit")
        if trouve is None:
            continue
        arguments, dossier = trouve
        globale, chemins = _lire_arguments(arguments, nom)
        if globale:
            return f"`git {nom} {globale}` indexe tout l'arbre"
        for arg in chemins:
            if arg in (":/", ":(top)") or arg.startswith(":/"):
                return f"`git {nom} {arg}` indexe depuis la racine"
            if arg.startswith(":"):
                continue  # exclusion `:!fichier` : ne désigne rien à indexer
            if os.path.isdir(_joindre(dossier, arg)):
                return f"`git {nom} {arg}` indexe un DOSSIER"
            if _JOKER_TOTAL.search(arg):
                return f"`git {nom} {arg}` indexe tout un dossier par un joker"
    return None


def est_une_note(chemin: Path) -> bool:
    """PUR. Un fichier de notes écrit par plusieurs sessions."""
    return chemin.name in _NOTES or (chemin.suffix == ".md" and "notes" in chemin.parts)


def notes_indexees(commande: str, cwd: str) -> tuple[list[Path], bool]:
    """Les notes que la commande indexe ou commite par leur nom, et si une autre
    commande (écriture, test) tourne avant elles."""
    try:
        segments = _segments(commande or "")
    except ValueError:
        return [], False
    ici, notes, precede, avant = cwd, [], False, False
    for jetons in map(_sans_variables, segments):
        if not jetons:
            continue
        if jetons[0].lower() in _CHANGEMENTS_DE_DOSSIER:
            ici = _joindre(ici, jetons[-1]) if len(jetons) > 1 else ici
            continue
        trouve = _arguments_de_git(jetons, ici, *_AJOUTS)
        if trouve is None and (commit := _arguments_de_git(jetons, ici, "commit")):
            # `git commit … -- <note>` prend le fichier tel qu'il est alors.
            arguments, dossier = commit
            trouve = _lire_arguments(arguments, "commit")[1], dossier
        if trouve:
            arguments, dossier = trouve
            chemins = [
                Path(_joindre(dossier, a)) for a in arguments if not a.startswith(("-", ":"))
            ]
            ici_notes = [c for c in chemins if est_une_note(c) and c.is_file()]
            notes += [c for c in ici_notes if c not in notes]
            precede = precede or (avant and bool(ici_notes))
        elif os.path.basename(jetons[0]).lower() not in _SANS_ECRITURE:
            avant = True
    return notes, precede


def _diff(note: Path) -> str:
    """Ce qu'un commit de la note emporterait, contre HEAD ("" si illisible)."""
    fini = subprocess.run(
        ["git", "-C", str(note.parent), "diff", "HEAD", "--no-color", "-U0", "--", note.name],
        capture_output=True,
        timeout=8,
    )
    return fini.stdout.decode("utf-8", "replace") if fini.returncode == 0 else ""


def _passage(ligne: str, autre: str | None) -> str:
    """PUR. La ligne, réduite autour de ce qui la distingue de `autre` : les notes
    ont des lignes de milliers de caractères, où couper au début cache tout."""
    debut = fin = 0
    if autre is not None:
        debut = len(os.path.commonprefix([ligne, autre]))
        reste = min(len(ligne), len(autre)) - debut
        fin = len(os.path.commonprefix([ligne[::-1], autre[::-1]])[:reste])
    de, a = max(0, debut - 40), len(ligne) - max(0, fin - 40)
    vu = ligne[de:a]
    if len(vu) > _LARGEUR:
        vu, a = vu[:_LARGEUR], 0
    return ("…" if de else "") + vu + ("…" if a < len(ligne) else "")


def _lignes_changees(diff: str) -> list[str]:
    """PUR. Les lignes retirées et ajoutées d'un `git diff -U0`, chacune réduite à
    ce qui change quand un bloc en remplace autant qu'il en ajoute."""
    sortie = []
    for bloc in re.split(r"^@@[^\n]*\n", diff, flags=re.M)[1:]:
        lignes = [li.rstrip("\r") for li in bloc.split("\n")]
        moins = [li[1:] for li in lignes if li.startswith("-")]
        plus = [li[1:] for li in lignes if li.startswith("+")]
        paires = len(moins) == len(plus)
        sortie += [f"-{_passage(m, plus[k] if paires else None)}" for k, m in enumerate(moins)]
        sortie += [f"+{_passage(x, moins[k] if paires else None)}" for k, x in enumerate(plus)]
    return sortie


def refus_des_notes(commande: str, cwd: str, session: str, memoire: Path) -> str | None:
    """Le refus qui MONTRE les lignes à relire, ou None si rien ne change ou si
    cette session a déjà vu exactement ce contenu."""
    notes, precede = notes_indexees(commande, cwd)
    diffs = {str(n.resolve()): d for n in notes if (d := _diff(n))}
    if precede:
        return (
            "Notes partagées entre sessions : `git add` / `git commit` de "
            f"{', '.join(n.name for n in notes)} se lance SEUL, après l'écriture et les tests "
            "(ce qui part doit être ce qui vient d'être relu)."
        )
    if not diffs:
        return None
    fichier = memoire / f"{hashlib.sha256(session.encode()).hexdigest()[:16]}.json"
    try:
        vus = json.loads(fichier.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        vus = {}
    empreintes = {n: hashlib.sha256(d.encode()).hexdigest() for n, d in diffs.items()}
    nouveaux = [n for n in diffs if vus.get(n) != empreintes[n]]
    if not nouveaux:
        return None
    memoire.mkdir(parents=True, exist_ok=True)
    fichier.write_text(json.dumps({**vus, **empreintes}), encoding="utf-8")
    texte = []
    for n in nouveaux:
        lignes = _lignes_changees(diffs[n])
        texte.append(f"== {n}")
        texte += lignes[:_LIGNES_MONTREES]
        if len(lignes) > _LIGNES_MONTREES:
            texte.append(f"… {len(lignes) - _LIGNES_MONTREES} ligne(s) de plus : `git diff HEAD`")
    return (
        "Notes partagées entre sessions : voici ce qui partirait. Si TOUT est de cette session, "
        "relancer la même commande ; sinon prévenir l'autre session d'abord.\n" + "\n".join(texte)
    )


def main() -> int:
    # Claude Code lit la réponse en UTF-8 ; la console Windows écrirait en cp1252.
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        entree = json.load(sys.stdin)
    except ValueError:
        return 0
    commande = (entree.get("tool_input") or {}).get("command") or ""
    cwd = entree.get("cwd") or os.getcwd()
    motif = refus(commande, cwd)
    if motif:
        motif += (
            " — règle « Git » de PROJET.md : `git status`, puis indexer les fichiers un par "
            "un (le travail d'une autre session passerait dans le commit)."
        )
    else:
        memoire = Path(tempfile.gettempdir(), "garde_git_add_notes")
        try:
            motif = refus_des_notes(commande, cwd, str(entree.get("session_id") or ""), memoire)
        except (OSError, subprocess.SubprocessError):
            motif = None  # le hook ne bloque que ce qu'il sait lire
    if motif:
        json.dump(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": motif,
                }
            },
            sys.stdout,
            ensure_ascii=False,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
