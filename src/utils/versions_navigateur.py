"""Le Chromium des crawls est-il à jour ?

Le navigateur que lance patchright est un binaire téléchargé une fois
(`patchright install chromium`), figé avec la version de la bibliothèque : ni
Windows Update ni la mise à jour de Chrome ne le touchent. Resté en 148 de juin
à décembre 2026 (Chrome installé : 158), il a fait boucler Cloudflare sur le
crawl Genius du 2026-11-29 au 2026-12-02, même défi résolu à la main ; mis à
jour (156), 20 pages sur 20 sont passées sans défi.

`avertissement_navigateur()` compare sa version majeure à celle du Chrome
installé (repère de ce que les sites voient de plus courant) et rend une phrase
à afficher, ou None. Lu au départ de chaque lot (`scripts/lot_runs.py`).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from importlib import util as importlib_util
from pathlib import Path

#: Retard toléré, en versions majeures (Chrome en sort une toutes les ~4 semaines).
RETARD_MAX = 3

_VERSION = re.compile(r"^(\d+)\.\d+\.\d+\.\d+$")


@dataclass(frozen=True)
class ChromiumDuCrawl:
    version: str
    revision: str
    installe: bool

    @property
    def majeure(self) -> int:
        return int(self.version.split(".")[0])


def chromium_de_patchright(paquet: Path | None = None, navigateurs: Path | None = None):
    """Version et révision du Chromium attendu par patchright (son `browsers.json`),
    et s'il est installé ; None si patchright est absent ou illisible."""
    return chromium_de("patchright", paquet, navigateurs)


def chromium_de(
    bibliotheque: str, paquet: Path | None = None, navigateurs: Path | None = None
) -> ChromiumDuCrawl | None:
    """Le Chromium que lance `bibliotheque` (« patchright » ou « playwright » : chacune
    télécharge le sien, à sa version), lu dans son `browsers.json`."""
    if paquet is None:
        spec = importlib_util.find_spec(bibliotheque)
        if spec is None or not spec.submodule_search_locations:
            return None
        paquet = Path(next(iter(spec.submodule_search_locations)))
    fichier = paquet / "driver" / "package" / "browsers.json"
    try:
        donnees = json.loads(fichier.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    for b in donnees.get("browsers", []):
        if b.get("name") == "chromium" and b.get("browserVersion") and b.get("revision"):
            if navigateurs is None:
                navigateurs = Path(
                    os.getenv("PLAYWRIGHT_BROWSERS_PATH")
                    or Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "ms-playwright"
                )
            installe = (navigateurs / f"chromium-{b['revision']}").is_dir()
            return ChromiumDuCrawl(str(b["browserVersion"]), str(b["revision"]), installe)
    return None


def version_majeure_de_chrome(chrome: str | Path | None) -> int | None:
    """Version majeure du Chrome installé, lue au nom du dossier de version voisin
    de `chrome.exe` (« 158.0.8127.89 ») ; None sans Chrome."""
    if not chrome:
        return None
    try:
        dossiers = [p.name for p in Path(chrome).parent.iterdir() if p.is_dir()]
    except OSError:
        return None
    majeures = [int(m[1]) for m in map(_VERSION.match, dossiers) if m]
    return max(majeures) if majeures else None


def juger(crawl: ChromiumDuCrawl | None, chrome_majeure: int | None) -> str | None:
    """La phrase d'avertissement, ou None si tout va bien (ou rien à comparer)."""
    if crawl is None:
        return None
    if not crawl.installe:
        return (
            f"Chromium {crawl.version} de patchright NON INSTALLÉ "
            f"(révision {crawl.revision}) : lancer `patchright install chromium`"
        )
    if chrome_majeure is not None and chrome_majeure - crawl.majeure > RETARD_MAX:
        return (
            f"Chromium des crawls en {crawl.majeure}, Chrome installé en {chrome_majeure} "
            f"({chrome_majeure - crawl.majeure} versions de retard) : mettre à jour "
            "patchright puis `patchright install chromium` (Cloudflare se méfie d'un "
            "navigateur ancien)"
        )
    return None


def avertissement_navigateur() -> str | None:
    from src.scrapers.cdp_chrome import find_chrome

    return juger(chromium_de_patchright(), version_majeure_de_chrome(find_chrome()))
