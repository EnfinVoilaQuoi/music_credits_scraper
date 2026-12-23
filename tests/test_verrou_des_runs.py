"""Un seul run qui écrit à la fois en CTk (G4 de la revue du 2026-12-22)."""

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.gui.dialogs import report
from src.gui.workers import verrou

WORKERS = Path(__file__).resolve().parents[1] / "src" / "gui" / "workers"


@pytest.fixture
def app():
    etats = []
    a = SimpleNamespace(root=SimpleNamespace(after=lambda _d, fn: fn()), run_en_cours=None)
    a._update_buttons_state = lambda: etats.append(a.run_en_cours)
    a.etats = etats
    return a


def test_un_second_run_est_refuse_jusqu_a_la_fin_du_premier(app):
    assert verrou.reserver(app, "Streams")
    assert not verrou.reserver(app, "Identité")
    assert app.run_en_cours == "Streams"
    verrou.rendre(app)
    assert verrou.reserver(app, "Identité")
    assert app.etats == ["Streams", None, "Identité"]


def test_aucune_suppression_pendant_un_run(app):
    app.data_manager = None  # la sauvegarde ne doit même pas être tentée
    verrou.reserver(app, "Streams")
    assert not report.sauvegarder_avant(app, "suppression_morceau")


def test_tout_worker_a_scope_reserve_et_rend():
    """Crible : un `run_scope` de la GUI CTk passe par le verrou, et le rend
    dans un `finally`."""
    fautifs = []
    for fichier in WORKERS.parent.rglob("*.py"):
        source = fichier.read_text(encoding="utf-8")
        if "run_scope(" not in source:
            continue
        rendus = [
            n
            for t in ast.walk(ast.parse(source))
            if isinstance(t, ast.Try)
            for f in t.finalbody
            for n in ast.walk(f)
            if isinstance(n, ast.Attribute) and n.attr == "rendre"
        ]
        if "verrou.reserver(" not in source or not rendus:
            fautifs.append(fichier.name)
    assert not fautifs
