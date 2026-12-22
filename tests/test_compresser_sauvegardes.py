"""Le passage des sauvegardes en `.db.zst`, et leur extraction (2026-12-22)."""

import os
import sqlite3
from datetime import datetime, timedelta

import pytest

from scripts import compresser_sauvegardes as mod
from scripts import restore_from_backup
from src.utils.database_backup import DatabaseBackupManager


@pytest.fixture
def manager(tmp_path, monkeypatch):
    m = DatabaseBackupManager(str(tmp_path / "music.db"), str(tmp_path / "backups"))
    monkeypatch.setattr(mod, "get_backup_manager", lambda: m)
    monkeypatch.setattr(restore_from_backup, "get_backup_manager", lambda: m)
    return m


def _sauvegarde(manager, operation, age_jours):
    quand = datetime.now() - timedelta(days=age_jours)
    p = manager.backup_dir / f"backup_{operation}_{quand:%Y%m%d_%H%M%S}.db"
    conn = sqlite3.connect(p)
    conn.execute("CREATE TABLE artists (name TEXT)")
    conn.execute("INSERT INTO artists VALUES (?)", (operation,))
    conn.commit()
    conn.close()
    os.utime(p, (quand.timestamp(), quand.timestamp()))
    return p


def test_a_blanc_rien_ne_bouge(manager):
    p = _sauvegarde(manager, "before_x", 1)
    assert mod.main([]) == 0
    assert list(manager.backup_dir.iterdir()) == [p]


def test_compressee_puis_extraite_rend_la_meme_base(manager, tmp_path):
    p = _sauvegarde(manager, "before_x", 3)
    octets, date = p.read_bytes(), p.stat().st_mtime
    p.with_name(p.name + "-wal").write_bytes(b"")
    assert mod.main(["--apply"]) == 0
    (cible,) = manager.backup_dir.iterdir()
    assert cible.name == p.name + ".zst"
    assert cible.stat().st_mtime == pytest.approx(date)
    assert restore_from_backup.extraire(cible.name, tmp_path / "lue") == 0
    assert (tmp_path / "lue" / p.name).read_bytes() == octets


def test_une_relecture_infidele_garde_l_original(manager, monkeypatch):
    p = _sauvegarde(manager, "before_x", 1)

    def _infidele(source, cible):
        cible.write_bytes(b"autre")
        raise OSError("ne se relit pas à l'identique")

    monkeypatch.setattr(mod, "compresser", _infidele)
    with pytest.raises(OSError, match="ne se relit pas"):
        mod.main(["--apply"])
    assert list(manager.backup_dir.iterdir()) == [p]


def test_un_wal_non_vide_n_est_pas_touche(manager):
    p = _sauvegarde(manager, "before_x", 1)
    wal = p.with_name(p.name + "-wal")
    wal.write_bytes(b"x")
    mod.main(["--apply"])
    assert set(manager.backup_dir.iterdir()) == {p, wal}


def test_la_purge_ne_retire_que_les_sorties_et_seulement_sur_demande(manager):
    for i in range(10):  # le plancher : les dix plus récentes
        _sauvegarde(manager, "before_recente", 1 + i / 100)
    vieilles = [_sauvegarde(manager, "before_fetch_tracks", 5 + i / 40000) for i in range(3)]
    mod.main(["--apply"])
    assert all(v.exists() for v in vieilles[1:])
    mod.main(["--apply", "--purger"])
    restantes = [p.name for p in manager.backup_dir.iterdir() if "fetch" in p.name]
    assert restantes == [vieilles[0].name + ".zst"]  # la dernière du jour
