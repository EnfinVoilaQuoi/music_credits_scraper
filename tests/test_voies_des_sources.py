"""Crible AST : une source appelée à plusieurs endroits NOMME l'usage de chacun
(`observe(..., voie=…)`), sinon un usage qui répond cache celui qui est en panne
(2026-12-15 : la recherche d'ID Spotify derrière les pages `/embed/`)."""

import ast
from collections import defaultdict
from pathlib import Path

from src.observability.muettes import VOIES_EPROUVEES

RACINE = Path(__file__).resolve().parents[1]
#: Liste FERMÉE : source → pourquoi ses points d'appel sont UN seul usage.
UN_SEUL_USAGE = {
    "kworb": "`_fetch_and_parse_body` est le corps de `_fetch_and_parse`",
    "self.health_key": "`_crawl_page` et `acrawl_page` : jumeaux sync / async d'un même crawl",
}


def _nom(appel: ast.Call) -> str:
    f = appel.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def points_d_appel(code: str, fichier: str) -> list[tuple[str, str, str | None]]:
    """(source, lieu, voie ou None) des `observe()`, et des `requests_get()` d'une
    fonction sans `observe()` : un usage de plus, qui ne peut pas se nommer."""
    arbre = ast.parse(code)
    constantes = {
        n.targets[0].id: n.value.value
        for n in arbre.body
        if isinstance(n, ast.Assign)
        and isinstance(n.targets[0], ast.Name)
        and isinstance(n.value, ast.Constant)
    }
    points = []

    def source(appel: ast.Call) -> str:
        a = appel.args[0]
        if isinstance(a, ast.Constant):
            return str(a.value)
        return constantes.get(ast.unparse(a), ast.unparse(a))

    def lire(fonction: ast.AST) -> None:
        appels = [n for n in ast.walk(fonction) if isinstance(n, ast.Call) and n.args]
        observes = [a for a in appels if _nom(a) == "observe"]
        for a in observes:
            voie = next((ast.unparse(k.value) for k in a.keywords if k.arg == "voie"), None)
            points.append((source(a), f"{fichier}:{a.lineno}", voie))
        if not observes:
            for a in appels:
                if _nom(a) == "requests_get":
                    points.append((source(a), f"{fichier}:{a.lineno}", "(hors observation)"))

    for n in ast.walk(arbre):
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef):
            lire(n)
    return points


def _tous() -> dict[str, list[tuple[str, str | None]]]:
    par_source = defaultdict(list)
    for chemin in sorted((RACINE / "src").rglob("*.py")):
        if chemin.name == "source_usage.py":
            continue
        relatif = chemin.relative_to(RACINE).as_posix()
        for source, lieu, voie in points_d_appel(chemin.read_text(encoding="utf-8"), relatif):
            par_source[source].append((lieu, voie))
    return par_source


def anonymes(par_source) -> list[str]:
    return [
        f"{source} — {lieu}"
        for source, points in par_source.items()
        if len({lieu for lieu, _ in points}) > 1 and source not in UN_SEUL_USAGE
        for lieu, voie in points
        if voie in (None, "''")
    ]


def test_une_source_a_plusieurs_usages_les_nomme():
    sans_nom = anonymes(_tous())
    assert not sans_nom, "`observe()` sans `voie=` :\n" + "\n".join(sans_nom)


def test_le_crible_voit_un_oubli():
    code = (
        '_S = "deezer"\n'
        "def a():\n    with observe(_S, voie='album'): pass\n"
        "def b():\n    with observe(_S): pass\n"
    )
    par_source = defaultdict(list)
    for source, lieu, voie in points_d_appel(code, "x.py"):
        par_source[source].append((lieu, voie))
    assert anonymes(par_source) == ["deezer — x.py:5"]


def test_les_exceptions_et_les_voies_eprouvees_existent():
    par_source = _tous()
    assert set(UN_SEUL_USAGE) <= set(par_source)
    for source, voie in VOIES_EPROUVEES:
        assert voie in {ast.literal_eval(v) for _, v in par_source[source] if v and v[0] in "'\""}
