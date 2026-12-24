"""Garde STRUCTURELLE : toute écriture de la GUI Qt passe par le verrou d'écrivain
(`gui_qt.ecriture`, `persistence.ecrivain.geste`).

Un run garde des fiches en mémoire et les réécrit : un geste non protégé sur le même
artiste serait écrasé. Le crible refuse PAR DÉFAUT : tout ce que la GUI demande au
DataManager, aux pages désactivées ou à une fonction qui les reçoit est tenu pour une
écriture, sauf les LECTURES listées. Une méthode nouvelle se classe ici, ou se protège :
`@geste_d_ecriture`, `with geste(…)`, ou `ecrire(…, lambda: …)`.

Une zone protégée n'ouvre pas de boîte de dialogue : un run qui démarre attendrait la
réponse. (Le crible ne suit pas les appels : une boîte ouverte plus loin lui échappe.)
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

GUI = Path(__file__).resolve().parents[1] / "src" / "gui_qt"

#: Les objets qui donnent sur la base ou sur les pages désactivées.
PORTES = {"dm", "data_manager", "disabled", "deleted"}
#: Ce qui, passé en argument, permet d'écrire.
CLES = PORTES | {"runtime", "ctx_action"}

LECTURES = {
    "db_path",
    "corrections_revue",
    "get_artist_relations",
    "get_projets_for_artist",
    "get_track_editions",
    "get_track_releases",
    "resume_des_artistes",
    # Fonctions qui reçoivent le DataManager ou le Runtime, et ne font que lire :
    "analyser",
    "artiste_interroge",
    "charger",
    "chercher_formations",
    "noms_d_audit_pour",
    "noms_de_recherche_pour",
    "resoudre",
    "verifier",  # nouveautés : n'écrit que son cache
}

#: (fichier, fonction, nom) → pourquoi ce n'est pas un geste à protéger. FERMÉE.
EXCEPTIONS = {
    ("app.py", "main", "engine"): "branche le compteur d'usage des sources",
    ("app.py", "main", "fermer"): "fermeture du processus",
    ("fenetre.py", "_ouvrir_sante", "engine"): "la santé des sources, en lecture",
    ("certifs.py", "corps", "appliquer"): (
        "voie sans file des tâches (tests) : l'app met `certifs apply` en file"
    ),
}


def _parents(arbre: ast.AST) -> dict[ast.AST, ast.AST]:
    return {enfant: p for p in ast.walk(arbre) for enfant in ast.iter_child_nodes(p)}


def _nom(noeud: ast.AST) -> str:
    """Le dernier segment : `self.runtime.data_manager` → `data_manager`."""
    if isinstance(noeud, ast.Attribute):
        return noeud.attr
    return noeud.id if isinstance(noeud, ast.Name) else ""


def _ouvre_la_zone(noeud: ast.AST, enfant: ast.AST | None = None) -> bool:
    if isinstance(noeud, ast.FunctionDef):
        return any(_nom(d) == "geste_d_ecriture" for d in noeud.decorator_list)
    if isinstance(noeud, ast.With):
        gestes = any(
            isinstance(x, ast.Call) and _nom(x.func) == "geste"
            for item in noeud.items
            for x in ast.walk(item.context_expr)
        )
        return gestes and (enfant is None or enfant in noeud.body)
    if isinstance(noeud, ast.Call) and _nom(noeud.func) == "ecrire":
        return isinstance(enfant, ast.Lambda)
    return False


def _acces(arbre: ast.AST):
    """(nœud, nom) de tout ce qui peut écrire."""
    for n in ast.walk(arbre):
        if isinstance(n, ast.Attribute) and _nom(n.value) in PORTES:
            yield n, n.attr
        elif isinstance(n, ast.Call):
            nom = _nom(n.func)
            recus = [*n.args, *(k.value for k in n.keywords)]
            # Une majuscule : une fenêtre ou un contexte qu'on construit.
            if nom and not nom[0].isupper() and any(_nom(a) in CLES for a in recus):
                yield n, nom


def fautes(source: str, fichier: str) -> list[str]:
    arbre = ast.parse(source)
    parents = _parents(arbre)
    trouvees = []
    for noeud, nom in _acces(arbre):
        if nom in LECTURES:
            continue
        protege, fonction, enfant = False, "", noeud
        while (p := parents.get(enfant)) is not None:
            protege = protege or _ouvre_la_zone(p, enfant)
            if isinstance(p, ast.FunctionDef) and not fonction:
                fonction = p.name
            enfant = p
        if not protege and (fichier, fonction, nom) not in EXCEPTIONS:
            trouvees.append(f"{fichier}:{noeud.lineno} {fonction} → {nom}")
    for noeud in ast.walk(arbre):
        zones = []
        if _ouvre_la_zone(noeud):
            zones = noeud.body
        elif isinstance(noeud, ast.Call) and _nom(noeud.func) == "ecrire":
            zones = [a for a in noeud.args if isinstance(a, ast.Lambda)]
        for zone in zones:
            for x in ast.walk(zone):
                if isinstance(x, ast.Name) and x.id == "QMessageBox":
                    trouvees.append(f"{fichier}:{x.lineno} boîte de dialogue sous le verrou")
    return trouvees


def test_toute_ecriture_de_la_gui_qt_est_sous_le_verrou():
    sources = {p.name: p.read_text(encoding="utf-8") for p in sorted(GUI.glob("*.py"))}
    trouvees = [f for nom, s in sources.items() if nom != "ecriture.py" for f in fautes(s, nom)]
    assert trouvees == [], "protéger par gui_qt.ecriture, ou classer dans ce crible"


def test_aucune_exception_ni_lecture_perimee():
    vus, noms = set(), set()
    for p in GUI.glob("*.py"):
        arbre = ast.parse(p.read_text(encoding="utf-8"))
        parents = _parents(arbre)
        for noeud, nom in _acces(arbre):
            noms.add(nom)
            while noeud in parents and not isinstance(noeud, ast.FunctionDef):
                noeud = parents[noeud]
            vus.add((p.name, noeud.name if isinstance(noeud, ast.FunctionDef) else "", nom))
    assert set(EXCEPTIONS) <= vus
    assert noms >= LECTURES


@pytest.mark.parametrize(
    "corps,attendu",
    [
        ("self.dm.trancher_cas(1)", 1),
        ("dm = self.runtime.data_manager\n    dm.save_track(t)", 1),
        ("en_fond(self.runtime.data_manager.delete_track)", 1),  # passée sans être appelée
        ("revue_auto.corriger(self.dm, a)", 1),
        ("self.dm.get_track_editions(1)", 0),
        ("with geste(b, a):\n        self.dm.trancher_cas(1)", 0),
        ("with geste(b, a) if x else nullcontext():\n        self.dm.trancher_cas(1)", 0),
        ("ecrire(self, b, a, lambda: self.dm.trancher_cas(1))", 0),
        ("ecrire(self, b, a, self.dm.trancher_cas(1))", 1),  # écrit AVANT le verrou
        ("with geste(b, a):\n        QMessageBox.question(self, '', '')", 1),
    ],
)
def test_le_crible_voit_ce_qu_il_doit_voir(corps, attendu):
    assert len(fautes(f"def f(self):\n    {corps}\n", "x.py")) == attendu


def test_le_crible_voit_le_decorateur():
    source = "class F:\n    @geste_d_ecriture\n    def f(self):\n        self.dm.trancher_cas(1)\n"
    assert fautes(source, "x.py") == []
    assert len(fautes(source.replace("    @geste_d_ecriture\n", ""), "x.py")) == 1
