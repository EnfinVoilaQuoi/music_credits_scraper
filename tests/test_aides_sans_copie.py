"""Une aide de test ne se recopie pas (H13 de la revue du 2026-12-22).

Le crible compare les fonctions de module des tests par leur ARBRE (docstring et
nom ôtés) : deux copies passent, une troisième doit aller dans un module d'aide
(`tests/aide_fiches.py`). Les fixtures sont hors du crible : pytest les veut dans
le fichier ou dans `conftest.py`.
"""

import ast
from collections import defaultdict
from pathlib import Path

TESTS = Path(__file__).parent
#: Trois lignes ou moins : l'import coûterait autant que la copie.
LIGNES_MIN = 4
COPIES_MAX = 2

#: Copies d'avant le crible, à résorber quand on touche à leurs fichiers.
TOLEREES = {"_t": 3, "_artist": 3}


def _forme(fonction: ast.FunctionDef) -> str:
    corps = fonction.body
    if isinstance(corps[0], ast.Expr) and isinstance(corps[0].value, ast.Constant):
        corps = corps[1:]
    return ast.dump(fonction.args) + "".join(ast.dump(n) for n in corps)


def _copies(dossier: Path) -> dict[str, list[tuple[str, str]]]:
    formes = defaultdict(list)
    for fichier in sorted(dossier.glob("*.py")):
        for n in ast.parse(fichier.read_text(encoding="utf-8")).body:
            if (
                isinstance(n, ast.FunctionDef)
                and not n.name.startswith("test")
                and not n.decorator_list
                and n.end_lineno - n.lineno + 1 >= LIGNES_MIN
            ):
                formes[_forme(n)].append((fichier.name, n.name))
    return formes


def test_aucune_aide_en_trois_exemplaires():
    fautives = [
        copies
        for copies in _copies(TESTS).values()
        if len(copies) > max(COPIES_MAX, TOLEREES.get(copies[0][1], 0))
    ]
    assert not fautives, (
        "aide recopiée : la mettre dans tests/aide_fiches.py (ou un module d'aide voisin) et "
        f"l'importer — {fautives}"
    )


def test_le_crible_voit_une_copie(tmp_path):
    for i in range(3):
        (tmp_path / f"t{i}.py").write_text(
            f'def _f{i}(x):\n    """Doc {i}."""\n    y = x + 1\n    return y\n', encoding="utf-8"
        )
    assert [len(c) for c in _copies(tmp_path).values()] == [3]
