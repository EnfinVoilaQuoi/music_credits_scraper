"""Le hook « pas de `git add` d'un dossier » (règle « Git » de PROJET.md).

Le 2026-10-19, `git add tests/fixtures/cassettes/` et `git add -A .` sont
passés : la règle n'était qu'une leçon. `scripts/garde_git_add.py` est branché
en PreToolUse (Bash, PowerShell) par `.claude/settings.json`.
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "garde_git_add", RACINE / "scripts" / "garde_git_add.py"
)
garde = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(garde)


@pytest.fixture
def arbre(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("")
    (tmp_path / "notes").mkdir()
    return tmp_path


@pytest.mark.parametrize(
    "commande",
    [
        "git add .",
        "git add -A",
        "git add --all",
        "git add -u",
        "git add src",
        "git add src/",
        "git add -A . ':!AGENTS.md'",
        "git status && git add src/a.py src",
        "cd src && git add .",
        "git -C src add .",
        "git add :/",
        "git add -- src",
        "cd src\ngit add .",
        "python - <<'E'\nx = 1\nE\ngit add .",
        "# l'essai\ngit status\ngit add -A",
        # H6 de la revue du 2026-12-22 : tous passaient.
        "git add -Av",
        "git add -fu",
        "git stage .",
        "git add *",
        "git add src/*",
        "git add 'src/**'",
        "git commit -a -m x",
        "git commit -am 'un message'",
        "git commit -qam x",
        "git commit --all -m x",
        "git commit -m x src",
        "git commit -m x -- src",
        "GIT_EDITOR=true git commit -a",
    ],
)
def test_refuse_un_dossier_ou_tout_l_arbre(arbre, commande):
    assert garde.refus(commande, str(arbre))


@pytest.mark.parametrize(
    "commande",
    [
        "git add src/a.py",
        "git add src/a.py notes/absent.md",
        "git add '*.py'",
        "git status --short",
        "git commit -q -F - <<'EOF'\ngit add . l'artiste\nEOF",
        "echo 'git add .'",
        "git add 'non fermé",
        "git add src/*.py",
        "git stage src/a.py",
        "git commit -m '-a'",
        "git commit -m 'retire -a' src/a.py",
        "git commit -mall",
        "git commit -uno -m src",
        "git commit --amend --no-edit",
        "git commit --author 'a <a@a>' -m x",
        "git commit -F -",
    ],
)
def test_laisse_passer_des_fichiers_nommes(arbre, commande):
    assert garde.refus(commande, str(arbre)) is None


def test_le_hook_repond_un_refus_json(arbre):
    entree = json.dumps({"tool_input": {"command": "git add ."}, "cwd": str(arbre)})
    sortie = subprocess.run(
        [sys.executable, str(RACINE / "scripts" / "garde_git_add.py")],
        input=entree,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout
    decision = json.loads(sortie)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"


def test_le_hook_est_branche():
    reglages = json.loads((RACINE / ".claude" / "settings.json").read_text(encoding="utf-8"))
    commandes = [
        h["command"]
        for bloc in reglages["hooks"]["PreToolUse"]
        if set(bloc["matcher"].split("|")) >= {"Bash", "PowerShell"}
        for h in bloc["hooks"]
    ]
    assert any("garde_git_add.py" in c for c in commandes)


@pytest.fixture
def depot(tmp_path):
    """Un dépôt avec une note commitée, puis modifiée."""
    racine = tmp_path / "depot"
    (racine / "notes").mkdir(parents=True)

    def git(*args):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=racine,
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    (racine / "notes" / "JOURNAL.md").write_text("ancien\n", encoding="utf-8")
    (racine / "a.py").write_text("", encoding="utf-8")
    git("add", "notes/JOURNAL.md", "a.py")
    git("commit", "-q", "-m", "x")
    (racine / "notes" / "JOURNAL.md").write_text("ancien\nà moi\n", encoding="utf-8")
    return racine


def _notes(depot, commande, session="s1"):
    return garde.refus_des_notes(commande, str(depot), session, depot.parent / "memoire")


ADD = "git add notes/JOURNAL.md"


def test_une_note_est_montree_puis_passe(depot):
    motif = _notes(depot, ADD)
    assert "+à moi" in motif and "ancien" not in motif
    assert _notes(depot, ADD) is None
    # Le commit qui suit, par le nom du fichier, est le même contenu.
    assert _notes(depot, "git commit -q -m x -- notes/JOURNAL.md") is None


def test_une_autre_session_a_ecrit_entre_temps(depot):
    """Le commit `115a4f3` du 2026-12-22 : l'entrée d'une autre session, écrite
    entre la relecture et le `git add`, est montrée à son tour."""
    _notes(depot, ADD)
    note = depot / "notes" / "JOURNAL.md"
    note.write_text(note.read_text(encoding="utf-8") + "à une autre\n", encoding="utf-8")
    assert "+à une autre" in _notes(depot, ADD)
    assert _notes(depot, ADD) is None


def test_chaque_session_relit_pour_elle(depot):
    _notes(depot, ADD)
    assert _notes(depot, ADD, session="s2")


@pytest.mark.parametrize(
    "commande",
    [
        "python ecrire.py && git add notes/JOURNAL.md",
        "python - <<'E'\nx = 1\nE\ngit add notes/JOURNAL.md",
        "pytest -q | tail -1\ngit add notes/JOURNAL.md",
    ],
)
def test_une_note_s_indexe_seule(depot, commande):
    _notes(depot, ADD)  # déjà relue : c'est l'enchaînement qui est refusé
    assert "SEUL" in _notes(depot, commande)


@pytest.mark.parametrize(
    "commande",
    [
        "git add a.py",
        "python x.py && git add a.py",
        "git commit -m 'notes/JOURNAL.md'",
        "git diff -- notes/JOURNAL.md",
        "cat notes/JOURNAL.md",
    ],
)
def test_le_reste_n_est_pas_concerne(depot, commande):
    assert _notes(depot, commande) is None


def test_une_note_inchangee_passe(depot):
    (depot / "notes" / "JOURNAL.md").write_text("ancien\n", encoding="utf-8")
    assert _notes(depot, ADD) is None


def test_depuis_un_autre_dossier_et_avec_des_prefixes(depot):
    commande = 'C="x"; export A=1\ncd depot\ngit status --short && git add notes/JOURNAL.md'
    motif = garde.refus_des_notes(commande, str(depot.parent), "s", depot.parent / "m")
    assert "+à moi" in motif


@pytest.mark.skipif(os.name != "nt", reason="chemins Git Bash : Windows seulement")
def test_les_chemins_de_git_bash_sont_lus(depot):
    bash = "/" + depot.drive[0].lower() + depot.as_posix()[2:]
    assert garde.refus(f"cd {bash} && git add .", "C:/")
    assert garde.refus(f"git -C {bash} add notes", "C:/")
    motif = garde.refus_des_notes(f"cd {bash} && {ADD}", "C:/", "s", depot.parent / "m")
    assert "+à moi" in motif


def test_une_longue_ligne_montre_le_passage_change(depot):
    """Les règles de PROJET.md tiennent sur des lignes de milliers de
    caractères : couper au début ne montrait rien du changement."""
    note = depot / "notes" / "JOURNAL.md"
    longue = "début " + "mot " * 500 + "{}" + " suite" * 500
    note.write_text(longue.format("avant") + "\n", encoding="utf-8")
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "y"],
        cwd=depot,
        check=True,
    )
    note.write_text(longue.format("après, ajouté") + "\n", encoding="utf-8")
    motif = _notes(depot, ADD)
    assert "après, ajouté" in motif and "avant" in motif
    assert "début" not in motif and len(motif) < 1200


def test_passage_court_ou_sans_ligne_en_face():
    assert garde._passage("abc abc", "abc") == "abc abc"
    assert garde._passage("x" * 500, None) == "x" * 200 + "…"
