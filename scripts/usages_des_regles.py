"""Combien de fois chaque sous-règle du panneau a tranché, et combien ont été défaites.

LECTURE seule. B13 de la revue du 2026-12-22 : revoir vers fin mars 2027 celles qui
ont servi moins de 3 fois. Le code (`Arbitrage.regle`) est au journal depuis le
2026-12-24 : une correction plus ancienne ne le porte pas, elle est comptée à part.

    python scripts/usages_des_regles.py [--seuil 3] [--tout]
"""

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

from sqlalchemy import text

_REGLES = Path(__file__).resolve().parent.parent / "src" / "services" / "panneau" / "regles"
_CODE = re.compile(r'\bregle="([^"]+)"')


def codes_du_code(dossier: Path = _REGLES) -> list[str]:
    """Tous les codes écrits dans les règles, doublons compris."""
    return [
        code
        for fichier in sorted(dossier.glob("*.py"))
        for code in _CODE.findall(fichier.read_text(encoding="utf-8"))
    ]


def usages(conn) -> tuple[Counter, Counter, int, str | None]:
    """(appliquées, défaites, corrections de règle sans code, date du premier code)."""
    appliquees, defaites = Counter(), Counter()
    sans_code, depuis = 0, None
    for code, n, retablies, premiere in conn.execute(
        text(
            "SELECT json_extract(annulation, '$.regle'), COUNT(*), COUNT(retablie_at), "
            "MIN(applied_at) FROM revue_corrections WHERE action LIKE 'regle:%' GROUP BY 1"
        )
    ):
        if code is None:
            sans_code = n
            continue
        appliquees[code], defaites[code] = n, retablies
        depuis = min(str(premiere), depuis or str(premiere))
    return appliquees, defaites, sans_code, depuis


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--seuil", type=int, default=3, help="montrer celles sous ce nombre d'usages")
    p.add_argument("--tout", action="store_true", help="montrer toutes les règles")
    a = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    from src.config import DATABASE_URL
    from src.persistence.moteur import creer_moteur

    base = Path(DATABASE_URL.removeprefix("sqlite:///"))
    if not base.exists():
        print(f"Aucune base à {base}")
        return 1
    with creer_moteur(base).connect() as conn:
        appliquees, defaites, sans_code, depuis = usages(conn)
    codes = set(codes_du_code())
    print(
        f"{len(codes)} sous-règles ; {sum(appliquees.values())} correction(s) codée(s) depuis "
        f"{(depuis or 'jamais')[:10]}, {sans_code} plus anciennes sans code"
    )
    for code in sorted(codes | set(appliquees), key=lambda c: (-appliquees[c], c)):
        if a.tout or appliquees[code] < a.seuil or defaites[code]:
            retiree = "" if code in codes else "  (n'est plus dans le code)"
            print(f"{appliquees[code]:>6}  {defaites[code]:>3} défaite(s)  {code}{retiree}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
