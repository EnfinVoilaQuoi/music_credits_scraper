"""Les imports de `src/` ne refont pas un nœud (§6 de la revue du 2026-12-22).

Mesuré le 2026-12-23 : 132 modules sur 327 dans un même cycle, imports faits dans
des fonctions compris. `src/utils/__init__.py` en faisait l'essentiel, puis les
imports de `utils` vers `services`. Le plafond ne monte pas : s'il rougit, la
fonction partagée descend d'une couche (`src/utils`), elle ne s'importe pas à
l'envers.
"""

import ast
from pathlib import Path

RACINE = Path(__file__).parents[1]

#: Le plus gros cycle restant, celui de la fenêtre CTk (`src.gui`, gelée).
PLUS_GROS_CYCLE = 19


def _modules() -> dict[str, Path]:
    chemins = (RACINE / "src").rglob("*.py")
    return {
        ".".join(p.relative_to(RACINE).with_suffix("").parts).removesuffix(".__init__"): p
        for p in chemins
    }


def _imports(nom: str, chemin: Path, modules: dict[str, Path]) -> set[str]:
    """Les modules de `src` que celui-ci importe, où que ce soit dans son code,
    paquets traversés compris (leur `__init__` s'exécute)."""
    vus = set()
    for noeud in ast.walk(ast.parse(chemin.read_text(encoding="utf-8"))):
        if isinstance(noeud, ast.Import):
            vus |= {a.name for a in noeud.names}
        elif isinstance(noeud, ast.ImportFrom):
            base = noeud.module or ""
            if noeud.level:
                paquet = nom if chemin.name == "__init__.py" else nom.rpartition(".")[0]
                for _ in range(noeud.level - 1):
                    paquet = paquet.rpartition(".")[0]
                base = f"{paquet}.{base}" if base else paquet
            vus |= {base, *(f"{base}.{a.name}" for a in noeud.names)}
    for module in list(vus):
        while "." in module:
            module = module.rpartition(".")[0]
            vus.add(module)
    return (vus & modules.keys()) - {nom}


def _graphe() -> dict[str, set[str]]:
    modules = _modules()
    return {nom: _imports(nom, chemin, modules) for nom, chemin in modules.items()}


def _cycles(graphe: dict[str, set[str]]) -> list[set[str]]:
    """Les composantes fortement connexes (Kosaraju), la plus grosse d'abord."""
    ordre, vus = [], set()
    for depart in graphe:
        pile = [(depart, iter(graphe[depart]))] if depart not in vus else []
        vus.add(depart)
        while pile:
            noeud, suite = pile[-1]
            for voisin in suite:
                if voisin not in vus:
                    vus.add(voisin)
                    pile.append((voisin, iter(graphe[voisin])))
                    break
            else:
                ordre.append(noeud)
                pile.pop()
    envers = {n: set() for n in graphe}
    for n, voisins in graphe.items():
        for v in voisins:
            envers[v].add(n)
    composantes, places = [], set()
    for depart in reversed(ordre):
        if depart in places:
            continue
        composante, pile = set(), [depart]
        while pile:
            noeud = pile.pop()
            if noeud not in places:
                places.add(noeud)
                composante.add(noeud)
                pile += envers[noeud] - places
        composantes.append(composante)
    return sorted(composantes, key=len, reverse=True)


def test_le_plus_gros_cycle_ne_regrossit_pas():
    pire = _cycles(_graphe())[0]
    assert len(pire) <= PLUS_GROS_CYCLE, sorted(pire)


def test_utils_n_importe_jamais_services():
    fautifs = {
        (nom, cible)
        for nom, cibles in _graphe().items()
        if nom.startswith("src.utils")
        for cible in cibles
        if cible.startswith("src.services")
    }
    assert fautifs == set()


def test_le_paquet_utils_ne_charge_rien():
    assert _graphe()["src.utils"] == set()


def test_le_calcul_voit_un_cycle():
    """Le témoin : un import relatif, un paquet et une boucle de trois."""
    graphe = {"a": {"b"}, "b": {"c"}, "c": {"a"}, "d": {"a"}}
    assert _cycles(graphe)[0] == {"a", "b", "c"}
