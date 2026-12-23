"""Le dépôt des morceaux (`TrackRepository`), lu en entier par les cribles.

Ils lisaient `track_repository.py` par un chemin en dur : une méthode déplacée
dans une classe mixte de `src/utils/depot/` leur aurait échappé SANS que rien ne
rougisse (§6 de la revue du 2026-12-22).
"""

import ast
from pathlib import Path

UTILS = Path(__file__).resolve().parents[1] / "src" / "utils"

#: Le dépôt en compte 265 le 2026-12-23 : bien moins, un fichier manque à la lecture.
METHODES_MIN = 255


def fichiers_du_depot() -> list[Path]:
    return [UTILS / "track_repository.py", *sorted((UTILS / "depot").glob("*.py"))]


def arbre_du_depot() -> ast.Module:
    """Tous les fichiers du dépôt en UN module."""
    corps = []
    for fichier in fichiers_du_depot():
        corps += ast.parse(fichier.read_text(encoding="utf-8")).body
    return ast.Module(body=corps, type_ignores=[])


def methodes_du_depot() -> dict[str, ast.AST]:
    """`{nom: méthode}` de toutes les classes du dépôt."""
    methodes: dict[str, ast.AST] = {}
    for classe in arbre_du_depot().body:
        if not isinstance(classe, ast.ClassDef):
            continue
        for n in classe.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert n.name not in methodes, f"{n.name} dans deux classes du dépôt"
                methodes[n.name] = n
    assert len(methodes) >= METHODES_MIN, f"{len(methodes)} méthodes lues"
    return methodes
