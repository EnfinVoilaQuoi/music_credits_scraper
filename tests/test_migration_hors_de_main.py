"""La vraie base ne reçoit que les migrations de `main`.

Le 2026-12-31, une branche ouverte dans le dossier principal l'a passée en e79 rien qu'en
l'ouvrant : `main` ne savait plus la lire.
"""

import sqlite3
import subprocess
from contextlib import closing

import pytest

from src.persistence import bootstrap
from src.utils import donnees_lues


@pytest.fixture
def depot(tmp_path):
    """Un dépôt git à la branche `main`, avec une migration commitée."""

    def git(*args):
        identite = ["-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "-C", str(tmp_path), *identite, *args], check=True)

    versions = tmp_path / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "e1_base.py").write_text("x", encoding="utf-8")
    git("init", "-q", "-b", "main")
    git("add", "alembic/versions/e1_base.py")
    git("commit", "-q", "-m", "e1")
    git("switch", "-q", "-c", "branche")
    return tmp_path


def _versions(depot, *noms):
    for nom in noms:
        (depot / "alembic" / "versions" / nom).touch()
    return [depot / "alembic" / "versions" / nom for nom in noms]


def test_la_migration_d_une_branche_est_absente_de_main(depot):
    fichiers = _versions(depot, "e1_base.py", "e2_branche.py")
    assert bootstrap.absentes_de_main(fichiers, depot) == ["e2_branche.py"]


def test_sans_git_rien_ne_se_verifie(tmp_path):
    assert bootstrap.absentes_de_main(_versions_sans_git(tmp_path), tmp_path) == []


def _versions_sans_git(tmp_path):
    (tmp_path / "alembic" / "versions").mkdir(parents=True)
    return _versions(tmp_path, "e2_branche.py")


@pytest.fixture
def base_en_retard(tmp_path, monkeypatch):
    """Une base d'une révision en arrière, et le compte des sauvegardes demandées."""
    from alembic.script import ScriptDirectory

    chemin = str(tmp_path / "base.db")
    bootstrap.upgrade_to_head(chemin)
    script = ScriptDirectory.from_config(bootstrap.make_alembic_config())
    avant = script.get_revision(script.get_current_head()).down_revision
    with closing(sqlite3.connect(chemin)) as c:
        c.execute("UPDATE alembic_version SET version_num = ?", (avant,))
        c.commit()
    sauvegardes = []
    monkeypatch.setattr(
        "src.utils.database_backup.DatabaseBackupManager.create_backup",
        lambda self, nom: sauvegardes.append(nom),
    )
    return chemin, sauvegardes


def test_la_vraie_base_refuse_la_migration_d_une_branche(base_en_retard, monkeypatch):
    chemin, sauvegardes = base_en_retard
    monkeypatch.setattr(donnees_lues, "est_la_base_du_depot", lambda _c: True)
    monkeypatch.setattr(bootstrap, "absentes_de_main", lambda f, _d: [x.name for x in f])
    avant = bootstrap._current_revision(chemin)
    with pytest.raises(bootstrap.MigrationHorsDeMain, match="copie_base"):
        bootstrap.upgrade_to_head(chemin)
    assert bootstrap._current_revision(chemin) == avant and sauvegardes == []


def test_une_copie_se_migre_depuis_une_branche(base_en_retard, monkeypatch):
    chemin, sauvegardes = base_en_retard
    monkeypatch.setattr(bootstrap, "absentes_de_main", lambda f, _d: [x.name for x in f])
    bootstrap.backup_before_upgrade(chemin)
    assert sauvegardes == ["before_alembic_upgrade"]


def test_la_vraie_base_accepte_une_migration_de_main(base_en_retard, monkeypatch):
    chemin, sauvegardes = base_en_retard
    monkeypatch.setattr(donnees_lues, "est_la_base_du_depot", lambda _c: True)
    monkeypatch.setattr(bootstrap, "absentes_de_main", lambda _f, _d: [])
    bootstrap.backup_before_upgrade(chemin)
    assert sauvegardes == ["before_alembic_upgrade"]
