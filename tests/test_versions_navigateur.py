"""Garde du navigateur des crawls (2026-12-02 : Chromium 148 resté six mois,
Cloudflare bouclait sur Genius)."""

import json

from src.utils.versions_navigateur import (
    ChromiumDuCrawl,
    chromium_de_patchright,
    juger,
    version_majeure_de_chrome,
)


def _paquet(tmp_path, version="156.0.8078.4", revision="1248"):
    d = tmp_path / "patchright" / "driver" / "package"
    d.mkdir(parents=True)
    navigateurs = [
        {"name": "chromium", "revision": revision, "browserVersion": version},
        {"name": "firefox", "revision": "1", "browserVersion": "150.0"},
    ]
    (d / "browsers.json").write_text(json.dumps({"browsers": navigateurs}), encoding="utf-8")
    return tmp_path / "patchright"


def test_lit_la_version_et_voit_si_elle_est_installee(tmp_path):
    nav = tmp_path / "ms-playwright"
    (nav / "chromium-1248").mkdir(parents=True)
    c = chromium_de_patchright(_paquet(tmp_path), nav)
    assert c == ChromiumDuCrawl("156.0.8078.4", "1248", True)
    assert c.majeure == 156


def test_non_installe(tmp_path):
    c = chromium_de_patchright(_paquet(tmp_path), tmp_path / "vide")
    assert c is not None and not c.installe
    assert "NON INSTALLÉ" in juger(c, 158)


def test_version_de_chrome_par_son_dossier(tmp_path):
    app = tmp_path / "Application"
    for nom in ("157.0.1.2", "158.0.8127.89", "SetupMetrics"):
        (app / nom).mkdir(parents=True)
    (app / "chrome.exe").write_bytes(b"")
    assert version_majeure_de_chrome(app / "chrome.exe") == 158
    assert version_majeure_de_chrome(None) is None


def test_retard_juge():
    a_jour = ChromiumDuCrawl("156.0.8078.4", "1248", True)
    assert juger(a_jour, 158) is None
    assert juger(a_jour, None) is None
    vieux = ChromiumDuCrawl("148.0.7778.96", "1223", True)
    assert "10 versions de retard" in juger(vieux, 158)
    assert juger(None, 158) is None


def test_rapport_ne_garde_que_les_paquets_surveilles():
    import importlib.util
    from pathlib import Path

    chemin = Path(__file__).resolve().parent.parent / "scripts" / "paquets_en_retard.py"
    spec = importlib.util.spec_from_file_location("paquets_en_retard", chemin)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    pip = [
        {"name": "Crawl4AI", "version": "0.9.0", "latest_version": "0.9.6"},
        {"name": "lxml", "version": "5.4.0", "latest_version": "6.2.1"},
        {"name": "PyQt6", "version": "6.11.0", "latest_version": "6.12.1"},
    ]
    assert [n for n, *_ in m.en_retard(pip)] == ["Crawl4AI", "PyQt6"]
