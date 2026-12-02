"""Paquets SURVEILLÉS en retard, et le navigateur des crawls. Lecture seule.

    python scripts/paquets_en_retard.py

Rapport mensuel (étape de `/bilan`, premier bilan du mois) : `pip list
--outdated` filtré sur les paquets dont un retard coûte (navigateur, scrapers,
clients d'API, interface Qt), puis la garde du navigateur
(`versions_navigateur`). On décide ensuite paquet par paquet : changelog lu,
mise à jour, `constraints.txt` aligné, suite de tests, essai réel du chemin.
Origine : Chromium 148 resté de juin à décembre 2026, Cloudflare bouclait sur
Genius (2026-12-02).
"""

from __future__ import annotations

import json
import subprocess
import sys

from src.utils.versions_navigateur import avertissement_navigateur, chromium_de_patchright

#: Paquet → pourquoi il est surveillé. Noms comparés en minuscules, « _ » = « - ».
SURVEILLES = {
    "patchright": "navigateur des crawls (Genius, RIAA, Spotify en repli)",
    "playwright": "navigateur (crawl4ai, spotapi)",
    "crawl4ai": "moteur des crawls",
    "spotapi": "requêtes internes Spotify (projet jeune, à suivre)",
    "ytmusicapi": "YouTube Music (suit les changements du site)",
    "httpx": "client HTTP des providers",
    "requests": "client HTTP des API",
    "musicbrainzngs": "MusicBrainz",
    "pyqt6": "interface Qt",
    "sqlalchemy": "base (version mineure : suite complète et copie de base)",
    "alembic": "migrations",
}


def _cle(nom: str) -> str:
    return nom.lower().replace("_", "-")


def en_retard(sortie_pip: list[dict]) -> list[tuple[str, str, str, str]]:
    """(nom, installé, dernier, raison) des seuls paquets surveillés, triés."""
    lignes = []
    for p in sortie_pip:
        raison = SURVEILLES.get(_cle(p.get("name", "")))
        if raison:
            lignes.append((p["name"], p.get("version", "?"), p.get("latest_version", "?"), raison))
    return sorted(lignes, key=lambda x: _cle(x[0]))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    brut = subprocess.run(
        [sys.executable, "-m", "pip", "list", "--outdated", "--format=json"],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        paquets = json.loads(brut.stdout or "[]")
    except ValueError:
        print(f"pip illisible : {brut.stderr.strip()[:300]}")
        return 1
    retard = en_retard(paquets)
    print(f"{len(paquets)} paquet(s) en retard, dont {len(retard)} surveillé(s) :")
    for nom, avant, apres, raison in retard:
        print(f"  {nom:14} {avant:>10} → {apres:<10} {raison}")
    crawl = chromium_de_patchright()
    if crawl:
        print(f"Chromium des crawls : {crawl.version} (installé : {crawl.installe})")
    alerte = avertissement_navigateur()
    print(f"⚠ Navigateur : {alerte}" if alerte else "Navigateur : à jour")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
