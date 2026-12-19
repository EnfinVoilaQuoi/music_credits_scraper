"""Registre des lectures MusicBrainz / Discogs PAR ARTISTE : quand, pour la dernière fois.

Lire toutes les parutions d'un artiste prend 2 à 3 min (une requête par parution,
au rythme des deux sources) : l'étape Identité ne les relit qu'après
`delai_constat_sortie_recente_jours`, sauf forcée (2026-12-19).

`data/lectures_hors_plateformes.json` : {artiste: date ISO}. Écriture atomique ;
un fichier illisible n'est JAMAIS réécrit (il serait vidé).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from src import config
from src.utils.fichiers_json import ecrire_atomique
from src.utils.logger import get_logger

logger = get_logger(__name__)


def _chemin() -> Path:
    return Path(config.DATA_DIR) / "lectures_hors_plateformes.json"


def _lire() -> dict | None:
    """Le registre ; vide si jamais écrit, None s'il est illisible."""
    chemin = _chemin()
    if not chemin.exists():
        return {}
    try:
        donnees = json.loads(chemin.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning(f"Registre des lectures hors plateformes illisible ({chemin.name}) : {e}")
        return None
    return donnees if isinstance(donnees, dict) else None


def a_relire(artiste: str, maintenant: datetime | None = None) -> bool:
    """Jamais lu, ou lu il y a plus longtemps que le délai."""
    try:
        vu = datetime.fromisoformat((_lire() or {}).get(artiste) or "")
    except (TypeError, ValueError):
        return True
    delai = timedelta(days=config.settings.delai_constat_sortie_recente_jours)
    return (maintenant or datetime.now()) - vu >= delai


def noter(artiste: str, quand: datetime | None = None) -> None:
    """Note que les parutions de `artiste` ont été lues EN ENTIER."""
    donnees = _lire()
    if donnees is None:
        return
    donnees[artiste] = (quand or datetime.now()).isoformat(timespec="seconds")
    ecrire_atomique(_chemin(), dict(sorted(donnees.items())))
