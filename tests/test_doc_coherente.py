"""La doc ne cite que ce qui existe (garde de la règle « une info, un seul fichier qui fait foi »).

Contrôle mécanique de `README.md` (dépôt public) et de `PROJET.md` (mémoire courte,
dépôt privé `therapie_studio`, ignoré quand il n'est pas à côté — en CI par exemple) :
- chaque chemin de code cité entre backticks (`src/…`, `scripts/…`, `tests/…`,
  `alembic/…`) existe ;
- chaque test cité par son nom (`test_xxx`, `TestXxx`) existe, en fichier ou en définition ;
- la liste des sous-commandes `python -m src.cli {a|b|…}` est exactement celle du parseur ;
- `WIP.md` et `CORRECTIFS.md` (même dossier que `PROJET.md`) n'ont pas de section
  « Résolus » : un point fait QUITTE le fichier, sa trace va au JOURNAL (décision
  utilisateur 2026-10-25) ;
- `PROJET.md` reste COURT (2026-12-22) : lu par chaque session et chaque sous-agent,
  il était passé de 12 000 à 154 000 octets en dix semaines. Le détail d'une règle va
  dans `memoire/<domaine>.md`, dont la section « Règles en vigueur » subit les mêmes
  contrôles de références que `PROJET.md`.

Le dossier des notes est celui du dépôt studio voisin, trouvé aussi depuis un
worktree (la garde y était muette, là où travaillent les agents : H13 de la revue du
2026-12-22) ; `NOTES_SCRAPER_DIR` en désigne
un autre (notes d'un worktree, avant leur fusion).

Ce test n'attrape pas une phrase fausse, seulement une référence morte : la
relecture du sens reste l'étape « cohérence de la doc » de `/bilan`.
"""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

import pytest

from src.cli import build_parser

RACINE = Path(__file__).resolve().parents[1]
README = RACINE / "README.md"


def depot_principal(racine: Path) -> Path:
    """Le dépôt dont `racine` est un worktree, ou `racine` elle-même. Un worktree a
    un FICHIER `.git` (« gitdir: <dépôt>/.git/worktrees/<nom> »)."""
    marque = racine / ".git"
    if not marque.is_file():
        return racine
    gitdir = Path(marque.read_text(encoding="utf-8").removeprefix("gitdir:").strip())
    return (racine / gitdir).resolve().parents[2]


NOTES = Path(
    os.environ.get("NOTES_SCRAPER_DIR")
    or depot_principal(RACINE).parent / "therapie_studio" / "notes" / "scraper"
)
PROJET = NOTES / "PROJET.md"
FICHIERS_DE_TRAVAIL = [NOTES / "WIP.md", NOTES / "CORRECTIFS.md"]

#: `PROJET.md` est chargé en entier par chaque session : son plafond ne se relève pas,
#: on range le détail (ou une règle entière) dans `memoire/<domaine>.md`.
PROJET_MAX_CARACTERES = 25_000
PROJET_MAX_LIGNE = 400
_OU_RANGER = (
    "Garder l'énoncé et sa garde ; le pourquoi, les mesures, les dates et les cas vont dans "
    "« Règles en vigueur » de memoire/<domaine>.md (index : MEMOIRE.md). Une règle qui ne vaut "
    "que dans son domaine et ne protège pas les données y va tout entière."
)

_BACKTICKS = re.compile(r"`([^`\n]+)`")
_CHEMIN = re.compile(r"(?<![\w/.])((?:src|scripts|tests|alembic)/[\w./-]*[\w/])")
_NOM_DE_TEST = re.compile(r"^(test_\w+|Test[A-Z]\w+)$")
_SOUS_COMMANDES = re.compile(r"src\.cli \{([^}]+)\}")
_REGLES_EN_VIGUEUR = re.compile(r"^## Règles en vigueur.*?(?=^## |\Z)", re.MULTILINE | re.DOTALL)
_TITRE_RESOLUS = re.compile(r"^#{1,6}\s.*\bRésolus\b", flags=re.MULTILINE)


def _docs() -> list[Path]:
    docs = [README]
    if PROJET.exists():
        docs.append(PROJET)
        docs.extend(sorted((NOTES / "memoire").glob("*.md")))
    return docs


def _texte(doc: Path) -> str:
    """Le texte à contrôler : de `memoire/`, la seule section « Règles en vigueur » (la
    suite est l'ancien CLAUDE.md, qui raconte aussi des modules disparus)."""
    texte = doc.read_text(encoding="utf-8")
    if doc.parent.name != "memoire":
        return texte
    section = _REGLES_EN_VIGUEUR.search(texte)
    return section.group(0) if section else ""


def _segments(doc: Path) -> list[str]:
    return _BACKTICKS.findall(_texte(doc))


def _noms_definis_dans_les_tests() -> set[str]:
    noms: set[str] = set()
    for fichier in (RACINE / "tests").rglob("*.py"):
        noms.add(fichier.stem)
        texte = fichier.read_text(encoding="utf-8", errors="replace")
        noms.update(re.findall(r"^\s*(?:def|class)\s+(\w+)", texte, flags=re.MULTILINE))
    return noms


@pytest.mark.parametrize("doc", _docs(), ids=lambda p: p.name)
def test_chemins_cites_existent(doc: Path) -> None:
    morts = sorted(
        {
            chemin
            for segment in _segments(doc)
            for chemin in _CHEMIN.findall(segment)
            if not (RACINE / chemin).exists()
        }
    )
    assert not morts, f"{doc.name} cite des chemins qui n'existent pas : {morts}"


@pytest.mark.parametrize("doc", _docs(), ids=lambda p: p.name)
def test_tests_cites_existent(doc: Path) -> None:
    connus = _noms_definis_dans_les_tests()
    cites = {s.strip() for s in _segments(doc) if _NOM_DE_TEST.match(s.strip())}
    morts = sorted(cites - connus)
    assert not morts, f"{doc.name} cite des tests qui n'existent pas : {morts}"


def _sous_commandes_du_parseur() -> set[str]:
    for action in build_parser()._actions:
        if isinstance(action, argparse._SubParsersAction):
            return set(action.choices)
    raise AssertionError("le parseur de src.cli n'a plus de sous-commandes")


@pytest.mark.parametrize("doc", _docs(), ids=lambda p: p.name)
def test_sous_commandes_cli_a_jour(doc: Path) -> None:
    attendues = _sous_commandes_du_parseur()
    for liste in _SOUS_COMMANDES.findall(_texte(doc)):
        citees = {nom.strip() for nom in liste.split("|")}
        assert citees == attendues, (
            f"{doc.name} : sous-commandes en trop {sorted(citees - attendues)}, "
            f"manquantes {sorted(attendues - citees)}"
        )


@pytest.mark.parametrize(
    "fichier", [f for f in FICHIERS_DE_TRAVAIL if f.exists()], ids=lambda p: p.name
)
def test_pas_de_section_resolus(fichier: Path) -> None:
    titres = _TITRE_RESOLUS.findall(fichier.read_text(encoding="utf-8"))
    assert not titres, (
        f"{fichier.name} a une section « Résolus » {titres} : un point fait quitte le "
        "fichier, sa trace va au JOURNAL (une ligne, date et commit)"
    )


def _trop_long(texte: str) -> list[str]:
    """PUR. Ce qui dépasse dans `PROJET.md` : sa taille, puis chaque ligne trop longue."""
    defauts = []
    if len(texte) > PROJET_MAX_CARACTERES:
        defauts.append(f"{len(texte)} caractères, plafond {PROJET_MAX_CARACTERES}")
    defauts += [
        f"ligne {n} : {len(ligne)} caractères, plafond {PROJET_MAX_LIGNE} ({ligne[:60]}…)"
        for n, ligne in enumerate(texte.splitlines(), start=1)
        if len(ligne) > PROJET_MAX_LIGNE
    ]
    return defauts


@pytest.mark.skipif(not PROJET.exists(), reason="dépôt studio absent (CI)")
def test_projet_reste_court() -> None:
    defauts = _trop_long(PROJET.read_text(encoding="utf-8"))
    assert not defauts, "PROJET.md déborde : " + " ; ".join(defauts) + ". " + _OU_RANGER


@pytest.mark.skipif(not PROJET.exists(), reason="dépôt studio absent (CI)")
def test_chaque_domaine_est_a_l_index_et_dans_projet() -> None:
    """Un détail que rien n'indique ne sera jamais lu."""
    fichiers = {f.name for f in (NOTES / "memoire").glob("*.md")}
    index = (NOTES / "MEMOIRE.md").read_text(encoding="utf-8")
    projet = PROJET.read_text(encoding="utf-8")
    assert not {f for f in fichiers if f"`memoire/{f}`" not in index}, "absent de MEMOIRE.md"
    assert not {f for f in fichiers if f"`{f}`" not in projet}, "absent du tableau de PROJET.md"


def test_le_plafond_voit_la_taille_et_la_ligne() -> None:
    assert _trop_long("court\n" * 10) == []
    assert _trop_long("x" * (PROJET_MAX_LIGNE + 1))[0].startswith("ligne 1 :")
    assert "plafond 25000" in _trop_long("court\n" * PROJET_MAX_CARACTERES)[0]


def test_les_notes_se_trouvent_depuis_un_worktree(tmp_path):
    depot = tmp_path / "depot"
    (depot / ".git" / "worktrees" / "w").mkdir(parents=True)
    worktree = depot / ".claude" / "worktrees" / "w"
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text(f"gitdir: {depot / '.git' / 'worktrees' / 'w'}\n", "utf-8")
    assert depot_principal(worktree) == depot.resolve()
    assert depot_principal(depot) == depot
