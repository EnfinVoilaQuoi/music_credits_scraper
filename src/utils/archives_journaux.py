"""Les vieux journaux de `data/logs`, compressés et JAMAIS effacés.

G13 de la revue du 2026-12-22 : 826 Mo de `<date>_scraper.log` depuis avril, sans
fin. Ils servent de preuve à des réparations (« qui a posé cet ID ? »,
`aligner_ids_spotify_principaux`, `repair_chimeres_genius`) : on les compresse
(`.log.zst`, relu et comparé avant de retirer l'original), on ne les purge pas.
"""

import io
import os
import sys
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import zstandard

from src.config import LOGS_DIR
from src.utils.database_backup import compresser
from src.utils.logger import get_logger

logger = get_logger(__name__)

#: Un journal plus récent reste en clair : c'est celui qu'on ouvre à la main.
EN_CLAIR = timedelta(days=30)

_MOTIF = "[0-9]" * 8 + "_*.log"


def archiver(dossier: Path, maintenant: datetime | None = None) -> int:
    """Compresse les journaux du jour qui n'ont plus bougé depuis `EN_CLAIR` et rend
    leur nombre. Un journal illisible ou encore ouvert reste en clair."""
    limite = ((maintenant or datetime.now()) - EN_CLAIR).timestamp()
    faits = gagnes = 0
    for journal in sorted(dossier.glob(_MOTIF)):
        archive = journal.with_name(f"{journal.name}.zst")
        # Un nom par processus : deux lancements peuvent archiver ensemble.
        partiel = journal.with_name(f"{journal.name}.{os.getpid()}.part")
        try:
            etat = journal.stat()
            if etat.st_mtime >= limite:
                continue
            compresser(journal, partiel)
            os.utime(partiel, (etat.st_atime, etat.st_mtime))
            os.replace(partiel, archive)
            journal.unlink()
        except OSError as e:
            partiel.unlink(missing_ok=True)
            logger.info(f"Journal {journal.name} non archivé : {e}")
            continue
        faits += 1
        gagnes += etat.st_size - archive.stat().st_size
    if faits:
        logger.info(f"🗜️ {faits} journal(aux) compressé(s), {gagnes / 1024**2:.0f} Mo rendus")
    return faits


def archiver_au_demarrage() -> None:
    """Au lancement de la CLI et des interfaces. Comme les journaux eux-mêmes, rien
    sous pytest : la suite ne touche pas au vrai `data/logs`."""
    if "pytest" not in sys.modules:
        archiver(LOGS_DIR)


def lignes_des_journaux(dossier: Path, suffixe: str = "_scraper.log") -> Iterator[str]:
    """Les lignes des journaux `<date><suffixe>`, en clair ou compressés, dans
    l'ordre des dates. L'original encore présent prime sur son archive."""
    journaux = {p.name.removesuffix(".zst"): p for p in dossier.glob(f"*{suffixe}.zst")}
    journaux |= {p.name: p for p in dossier.glob(f"*{suffixe}")}
    for _, chemin in sorted(journaux.items()):
        with open(chemin, "rb") as brut:
            archive = chemin.suffix == ".zst"
            flux = zstandard.ZstdDecompressor().stream_reader(brut) if archive else brut
            with io.TextIOWrapper(flux, encoding="utf-8", errors="replace") as texte:
                for ligne in texte:
                    yield ligne.rstrip("\r\n")
