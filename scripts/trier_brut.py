"""Trie le BRUT des sources : une lecture par requête lourde, pas de vieille recherche.

    python scripts/trier_brut.py                          # à blanc : ce qui partirait
    python scripts/trier_brut.py --apply --copie <copie complète de brut.db>

- YouTube Music et pages web Genius : la dernière version utilisable de chaque requête
  (`brut.lectures_de_trop`, la règle que suit déjà l'écriture) ;
- recherches YouTube Music non relues depuis 60 jours : retirées (rien ne les relit).

Décisions utilisateur du 2026-12-26. La suppression est DÉFINITIVE : `--apply` exige une
copie complète, plus récente que la dernière écriture triée. `VACUUM` rend la place (il
lui faut la taille du brut libre sur le disque). Aucun run ne doit tourner.
"""

import argparse
import itertools
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from src.persistence import brut

RECHERCHES_YTM = "https://music.youtube.com/youtubei/v1/search?"
JOURS_DES_RECHERCHES = 60


def a_retirer(conn, maintenant: datetime) -> dict[str, list[int]]:
    """`{raison: [id]}` des lignes à retirer."""
    seuil = (maintenant - timedelta(days=JOURS_DES_RECHERCHES)).isoformat(timespec="seconds")
    sortie: dict[str, list[int]] = {}
    for source in sorted(brut.SOURCES_A_UNE_LECTURE):
        lignes = conn.execute(
            "SELECT requete, id, statut, taille, derniere_lecture FROM brut WHERE source = ? "
            "ORDER BY requete, derniere_lecture DESC, id DESC",
            (source,),
        )
        for requete, groupe in itertools.groupby(lignes, key=lambda r: r[0]):
            groupe = list(groupe)
            if requete.startswith(RECHERCHES_YTM) and groupe[0][4] < seuil:
                sortie.setdefault("recherches de plus de 60 jours", []).extend(r[1] for r in groupe)
                continue
            de_trop = brut.lectures_de_trop(source, requete, [r[1:4] for r in groupe])
            sortie.setdefault(f"anciennes versions {source}", []).extend(de_trop)
    return sortie


def copie_valable(copie: Path, source: Path) -> str | None:
    """Pourquoi `copie` ne protège pas `source`, ou None."""
    if not copie.is_file() or copie.resolve() == source.resolve():
        return f"copie introuvable : {copie}"
    with (
        closing(sqlite3.connect(f"file:{copie.as_posix()}?mode=ro", uri=True)) as a,
        closing(sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)) as b,
    ):
        ici, la = (c.execute("SELECT COUNT(*), MAX(id) FROM brut").fetchone() for c in (b, a))
    return None if ici == la else f"la copie ({la}) n'est pas celle du brut d'aujourd'hui ({ici})"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--apply", action="store_true", help="supprime, puis VACUUM")
    p.add_argument("--copie", type=Path, help="copie complète du brut, exigée par --apply")
    args = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    source = brut.chemin_lu()
    with closing(sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)) as conn:
        partent = a_retirer(conn, datetime.now())
        for raison, ids in partent.items():
            octets = sum(
                conn.execute("SELECT LENGTH(corps) FROM brut WHERE id = ?", (i,)).fetchone()[0]
                for i in ids
            )
            print(f"{raison} : {len(ids)} ligne(s), {octets / 1e9:.2f} Go")
    if not args.apply:
        print("(à blanc — relancer avec --apply --copie <fichier>)")
        return 0
    refus = copie_valable(args.copie, source) if args.copie else "--apply exige --copie"
    taille = source.stat().st_size
    if refus is None and shutil.disk_usage(source.parent).free < taille * 1.1:
        refus = "pas assez de place libre pour VACUUM"
    if refus:
        print(f"❌ {refus}")
        return 1
    with closing(sqlite3.connect(source, timeout=5)) as conn:
        with conn:
            conn.executemany(
                "DELETE FROM brut WHERE id = ?", [(i,) for ids in partent.values() for i in ids]
            )
        print("Lignes supprimées, VACUUM…", flush=True)
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        verdict = conn.execute("PRAGMA quick_check").fetchone()[0]
    print(f"✅ {taille / 1e9:.1f} → {source.stat().st_size / 1e9:.1f} Go ({verdict})")
    return 0 if verdict == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
