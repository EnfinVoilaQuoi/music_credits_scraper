"""Les sources de durée lues par ID se nomment à UN endroit (E16, 2026-12-23)."""

import ast
from pathlib import Path

from src.utils import sources_par_id as s
from src.utils.vote_durees import FRAGILES

RACINE = Path(__file__).resolve().parents[1]
LISTES = {frozenset(x) for x in (s.CATALOGUES, s.TEMOINS_DE_L_AUDIO, s.TEMOINS_HORS_VIDEO)}


def _copies(code: str) -> list[int]:
    """Lignes d'un tuple, d'une liste ou d'un ensemble au contenu d'une des trois."""
    return [
        n.lineno
        for n in ast.walk(ast.parse(code))
        if isinstance(n, ast.Tuple | ast.List | ast.Set)
        and all(isinstance(e, ast.Constant) for e in n.elts)
        and frozenset(e.value for e in n.elts) in LISTES
    ]


def test_aucune_copie_des_listes():
    copies = [
        f"{f.relative_to(RACINE).as_posix()}:{ligne}"
        for f in sorted((RACINE / "src").rglob("*.py"))
        if f.name != "sources_par_id.py"
        for ligne in _copies(f.read_text(encoding="utf-8"))
    ]
    assert not copies, f"à lire dans `src/utils/sources_par_id.py` : {copies}"


def test_le_crible_voit_une_copie():
    assert _copies('X = frozenset({"apple_music", "deezer", "spotify_web"})') == [1]
    assert not _copies('X = ("deezer", "apple_music")')


def test_les_listes_tiennent_leur_promesse():
    toutes = set().union(*LISTES)
    assert not toutes & FRAGILES
    assert "youtube" not in s.TEMOINS_HORS_VIDEO  # la vidéo jugée se confirmerait
