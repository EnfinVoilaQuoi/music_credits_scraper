"""Le rejeu Kworb à blanc (`scripts/kworb_replay.py`) suit `update_kworb`."""

import ast
import importlib.util
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent


def test_l_enregistreur_a_toutes_les_methodes_appelees():
    """Une méthode du DataManager appelée par `update_kworb` et absente de
    l'enregistreur arrête le rejeu en route (`projet_d_album`, 2026-12-19)."""
    spec = importlib.util.spec_from_file_location(
        "kworb_replay", RACINE / "scripts" / "kworb_replay.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    source = (RACINE / "src" / "utils" / "update_kworb.py").read_text(encoding="utf-8")
    appelees = {
        n.func.attr
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "data_manager"
    }
    assert "projet_d_album" in appelees
    assert not {m for m in appelees if not hasattr(module._Enregistreur, m)}
