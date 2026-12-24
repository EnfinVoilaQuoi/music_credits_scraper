"""Le budget de l'API Genius : 10 000 requêtes par 24 h (mesuré le 2026-09-24).

Le compteur (`source_usage_daily.n_attempts`, les vraies requêtes ; `n_calls` compte
aussi celles qu'un run a sautées) est PAR JOUR, le quota par 24 h glissantes : la
veille compte pour les heures qui en restent dans la fenêtre. Une estimation, d'où
la marge."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from src.taches.ressources import etapes_du_cycle

QUOTA = 10_000
#: Au-delà, une discographie ne part plus : elle s'arrêterait en route.
SEUIL = 9_000
#: Un refus de Genius (429) vaut mieux qu'une estimation : on le laisse souffler.
REPOS_APRES_REFUS = timedelta(hours=1)


def consomme(args: Sequence[str]) -> bool:
    """PUR. Les commandes qui lisent une discographie entière à l'API ; les crédits
    lisent des PAGES, l'identité une centaine de requêtes par jour."""
    commande = args[0] if args else ""
    return (
        commande == "disco"
        or (commande == "cycle" and "disco" in etapes_du_cycle(args))
        or (commande == "veille" and "nouveautes" in args[1:2])
    )


def estimer(aujourd_hui: int, hier: int, maintenant: datetime) -> int:
    """PUR. Les requêtes des 24 dernières heures."""
    ecoule = (maintenant.hour * 60 + maintenant.minute) / (24 * 60)
    return round(aujourd_hui + hier * (1 - ecoule))


def raison_d_attendre(db_path: Path, maintenant: datetime) -> str | None:
    """Pourquoi ne pas lancer de discographie maintenant ; None = la voie est libre
    (ou le compteur illisible : il ne bloque jamais la file)."""
    hier = maintenant - timedelta(days=1)
    try:
        with closing(sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)) as c:
            par_jour = dict(
                c.execute(
                    "SELECT day, SUM(n_attempts) FROM source_usage_daily "
                    "WHERE source_key = 'genius_api' AND day >= ? GROUP BY day",
                    (f"{hier:%Y-%m-%d}",),
                )
            )
            refus = c.execute(
                "SELECT MAX(last_seen) FROM source_usage_daily "
                "WHERE source_key = 'genius_api' AND issue = 'blocked' AND day >= ?",
                (f"{hier:%Y-%m-%d}",),
            ).fetchone()[0]
        n = estimer(
            par_jour.get(f"{maintenant:%Y-%m-%d}") or 0,
            par_jour.get(f"{hier:%Y-%m-%d}") or 0,
            maintenant,
        )
        if refus and maintenant - datetime.fromisoformat(str(refus)) < REPOS_APRES_REFUS:
            return f"attend l'API Genius : elle a refusé à {str(refus)[11:16]}"
    except (sqlite3.Error, ValueError):
        return None
    if n >= SEUIL:
        return f"attend le quota Genius : ~{n} requêtes sur {QUOTA} en 24 h"
    return None
