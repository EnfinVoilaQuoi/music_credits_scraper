"""Aucun morceau de la base ne se montre à git (dépôt PUBLIC, 2026-12-23).

Pendant la conversion des sauvegardes, `backup_*.db.zst.part` apparaissait comme
non suivi : un `git add` aurait pu publier un bout de la base.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "chemin",
    [
        "data/music_credits.db",
        "data/music_credits.db-wal",
        "data/music_credits.db.before_restore",
        "data/backups/backup_x.db",
        "data/backups/backup_x.db.part",
        "data/backups/backup_x.db.part-wal",
        "data/backups/backup_x.db.zst",
        "data/backups/backup_x.db.zst.part",
        "data/backups/backup_x.db.zst.lue.part",
        "data/backups_essai/backup_x.db.zst.part",
        "data/fusions/20261222_1_dans_2.json.gz",
        "data/fusions/20261222_1_dans_2.json.gz.part",
    ],
)
def test_git_ignore_la_base_et_ses_copies(chemin):
    if shutil.which("git") is None or not (RACINE / ".git").exists():
        pytest.skip("hors d'un dépôt git")
    # --no-index : la règle elle-même, que le fichier existe ou non.
    code = subprocess.run(
        ["git", "-C", str(RACINE), "check-ignore", "-q", "--no-index", chemin], check=False
    ).returncode
    assert code == 0, f"{chemin} serait proposé à git add : compléter .gitignore"


def test_aucun_script_suivi_n_est_ignore():
    """Un script suivi par git mais ignoré échappe à ruff et black, qui lisent
    `.gitignore` : dix l'étaient (2026-12-23). Sa ligne `!scripts/<nom>.py`."""
    if shutil.which("git") is None or not (RACINE / ".git").exists():
        pytest.skip("hors d'un dépôt git")
    ignores = subprocess.run(
        ["git", "-C", str(RACINE), "ls-files", "-ci", "--exclude-standard", "scripts"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    assert not ignores, f"Ajouter leur ligne au .gitignore : {ignores}"
