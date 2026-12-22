"""Compresse les sauvegardes `.db` du dossier et applique la rétention (à blanc par défaut).

    python scripts/compresser_sauvegardes.py                   # la liste exacte
    python scripts/compresser_sauvegardes.py --apply           # compresse les gardées
    python scripts/compresser_sauvegardes.py --apply --purger  # et retire les autres

Une `.db` n'est retirée qu'une fois sa `.db.zst` relue à l'identique ; sa date de
fichier passe à la compressée (la rétention lit cette date). Une `.db` au `-wal`
non vide est laissée et signalée. Écrit le 2026-12-22, au passage aux `.db.zst`.
"""

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

from src.utils.database_backup import (
    COMPRESSE,
    ETAPES,
    a_garder,
    compresser,
    fichiers_de_sauvegarde,
    get_backup_manager,
    operation_de,
)


def plan(dossier: Path, maintenant: datetime) -> tuple[list[Path], list[Path]]:
    """(gardées, à retirer) selon la rétention ; lecture seule."""
    fichiers = sorted(fichiers_de_sauvegarde(dossier), key=lambda p: p.stat().st_mtime)
    dates = [datetime.fromtimestamp(p.stat().st_mtime) for p in fichiers]
    etapes = {i for i, p in enumerate(fichiers) if operation_de(p.name) in ETAPES}
    gardes = a_garder(dates, maintenant, etapes=etapes)
    return (
        [p for i, p in enumerate(fichiers) if i in gardes],
        [p for i, p in enumerate(fichiers) if i not in gardes],
    )


def retirer(fichier: Path) -> None:
    """La sauvegarde et ses fichiers d'accompagnement SQLite."""
    fichier.unlink()
    for suffixe in ("-wal", "-shm"):
        Path(f"{fichier}{suffixe}").unlink(missing_ok=True)


def compresser_sur_place(fichier: Path) -> str:
    """Remplace `x.db` par `x.db.zst` ; rend une ligne de compte rendu."""
    wal = Path(f"{fichier}-wal")
    if wal.exists() and wal.stat().st_size:
        return f"⚠ {fichier.name} : -wal non vide, laissée telle quelle"
    cible = fichier.with_name(fichier.name + COMPRESSE)
    if cible.exists():
        return f"⚠ {fichier.name} : {cible.name} existe déjà, rien n'est touché"
    partielle = cible.with_name(cible.name + ".part")
    try:
        compresser(fichier, partielle)
    except OSError:
        partielle.unlink(missing_ok=True)
        raise
    date = fichier.stat()
    os.utime(partielle, ns=(date.st_atime_ns, date.st_mtime_ns))
    avant = date.st_size
    partielle.replace(cible)
    retirer(fichier)
    return f"✅ {cible.name} : {avant / 1e6:.0f} → {cible.stat().st_size / 1e6:.0f} Mo"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="écrit (sinon à blanc)")
    parser.add_argument("--purger", action="store_true", help="retire aussi les non gardées")
    args = parser.parse_args(argv)
    gardees, sorties = plan(get_backup_manager().backup_dir, datetime.now())
    a_compresser = [p for p in gardees if p.suffix != COMPRESSE]
    print(
        f"{len(gardees)} gardée(s), dont {len(a_compresser)} à compresser ; {len(sorties)} sortie(s)"
    )
    for p in sorties:
        print(f"   sortie : {p.name}")
    if not args.apply:
        return 0
    for p in a_compresser:
        print(compresser_sur_place(p), flush=True)
    if args.purger:
        for p in sorties:
            retirer(p)
        print(f"🗑 {len(sorties)} retirée(s)")
    return 0


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
