"""Les vieux journaux se compressent et restent lisibles (G13, revue du 2026-12-22)."""

import os
from datetime import datetime, timedelta

from src.utils import archives_journaux as aj

_MAINTENANT = datetime(2026, 12, 24, 12, 0)


def _journal(dossier, nom, texte, jours):
    p = dossier / nom
    p.write_text(texte, encoding="utf-8")
    quand = (_MAINTENANT - timedelta(days=jours)).timestamp()
    os.utime(p, (quand, quand))
    return p


def test_un_vieux_journal_est_compresse_un_recent_reste_en_clair(tmp_path):
    vieux = _journal(tmp_path, "20261001_scraper.log", "ancien é\n" * 500, 84)
    recent = _journal(tmp_path, "20261220_scraper.log", "récent\n", 4)
    autre = _journal(tmp_path, "certifs_drake.txt", "note", 84)
    assert aj.archiver(tmp_path, _MAINTENANT) == 1
    assert not vieux.exists() and recent.exists() and autre.exists()
    archive = tmp_path / "20261001_scraper.log.zst"
    assert 0 < archive.stat().st_size < 500
    assert aj.archiver(tmp_path, _MAINTENANT) == 0


def test_les_lignes_se_lisent_dans_l_ordre_des_dates_compressees_ou_non(tmp_path):
    _journal(tmp_path, "20261001_scraper.log", "un é\ndeux\n", 84)
    _journal(tmp_path, "20261001_errors.log", "erreur\n", 84)
    _journal(tmp_path, "20261220_scraper.log", "trois\n", 4)
    aj.archiver(tmp_path, _MAINTENANT)
    assert list(aj.lignes_des_journaux(tmp_path)) == ["un é", "deux", "trois"]


def test_une_compression_ratee_garde_le_journal(tmp_path, monkeypatch):
    vieux = _journal(tmp_path, "20261001_scraper.log", "ancien\n", 84)

    def casse(source, cible):
        cible.write_bytes(b"x")
        raise OSError("disque plein")

    monkeypatch.setattr(aj, "compresser", casse)
    assert aj.archiver(tmp_path, _MAINTENANT) == 0
    assert vieux.read_text(encoding="utf-8") == "ancien\n"
    assert [p.name for p in tmp_path.iterdir()] == ["20261001_scraper.log"]
