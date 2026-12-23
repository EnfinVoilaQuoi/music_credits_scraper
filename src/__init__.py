# src/__init__.py
"""Music Credits Scraper - Récupération automatique des crédits musicaux"""

import os
import sys
from pathlib import Path

__version__ = "1.0.0"


def script_d_un_autre_checkout(
    script: str | None, racine: Path, pythonpath: str = ""
) -> str | None:
    """PUR (hors `is_file`). Pourquoi le script lancé (`__main__.__file__`)
    n'exécuterait pas le code de SON dossier, ou None.

    `python scripts/x.py` dans un worktree importe le `src` du checkout principal
    (installation `pip install -e .`) : la mesure porte sur le mauvais code sans
    que rien ne le dise. Un `src` désigné par PYTHONPATH est voulu (code figé d'un
    lot)."""
    if not script:
        return None
    chemin = Path(script).resolve()
    dossier = chemin.parent.parent
    if chemin.parent.name != "scripts" or dossier == racine:
        return None
    if not (dossier / "src" / "__init__.py").is_file():
        return None  # un script d'un autre projet
    if any(Path(p).resolve() == racine for p in pythonpath.split(os.pathsep) if p):
        return None
    return (
        f"{chemin.name} est lancé depuis {dossier}, mais `src` vient de {racine}. "
        f'Poser PYTHONPATH (PowerShell : $env:PYTHONPATH = "{dossier}") puis relancer.'
    )


_raison = script_d_un_autre_checkout(
    getattr(sys.modules.get("__main__"), "__file__", None),
    Path(__file__).resolve().parent.parent,
    os.environ.get("PYTHONPATH", ""),
)
if _raison:
    raise ImportError(_raison)
