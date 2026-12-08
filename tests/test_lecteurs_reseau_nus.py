"""Aucun appel réseau NU (`requests.get`, `httpx.post`…) hors des points prévus.

Règle « en rejeu, toute lecture d'une source passe par le brut » de PROJET.md,
mécanisée le 2026-12-08 : trois lecteurs Deezer en `requests` nu échappaient à
`brut.rejeu()`, et l'audit de la base appelait l'API pour de bon (~5 s par
appel, 75 s du panneau de 20Syl sur 90). Une lecture de source passe par le
shim `source_usage.requests_get`, une session branchée sur le brut, ou un
lecteur qui sert le brut en rejeu.

La liste ci-dessous est FERMÉE, avec la raison de chaque entrée : un nouvel
appel nu fait rougir ce test, et l'ajouter ici est une décision.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"

VERBES = {"get", "post", "put", "head", "request", "delete", "patch"}

AUTORISES = {
    "observability/source_usage.py": "le shim `requests_get` lui-même, qui sert le brut en rejeu",
    "utils/deezer_identity.py": "`_lire_json` : le brut en rejeu, le réseau sinon",
    "utils/source_health.py": "sondes de santé des sources, jamais en rejeu",
    "utils/image_downloader.py": "téléchargement d'images, pas une lecture de source",
    "gui/windows/backpackerz_photos.py": "fenêtre de photos, action manuelle",
    "api/ytmusic_api.py": "repli de résolution d'un handle YTM (page), hors de l'audit",
}


def _appel_nu(noeud: ast.Call) -> bool:
    f = noeud.func
    return (
        isinstance(f, ast.Attribute)
        and f.attr in VERBES
        and isinstance(f.value, ast.Name)
        and f.value.id in ("requests", "httpx")
    )


def _sites() -> dict[str, int]:
    sites: dict[str, int] = {}
    for chemin in SRC.rglob("*.py"):
        arbre = ast.parse(chemin.read_text(encoding="utf-8"))
        n = sum(1 for x in ast.walk(arbre) if isinstance(x, ast.Call) and _appel_nu(x))
        if n:
            sites[chemin.relative_to(SRC).as_posix()] = n
    return sites


def test_aucun_appel_reseau_nu_hors_des_points_prevus():
    hors_liste = {f: n for f, n in _sites().items() if f not in AUTORISES}
    assert not hors_liste, (
        "Appel réseau nu — passer par `source_usage.requests_get` ou servir le brut "
        f"en rejeu (`brut.rejeu_actif`), sinon justifier une entrée d'AUTORISES : {hors_liste}"
    )


def test_la_liste_ne_garde_pas_de_mort():
    """Une entrée qui n'appelle plus le réseau en nu sort de la liste (cliquet)."""
    morts = set(AUTORISES) - set(_sites())
    assert not morts, f"Plus aucun appel nu ici, retirer d'AUTORISES : {morts}"
