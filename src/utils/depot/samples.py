"""Samples et interpolations d'un morceau (`track_samples`, e79).

Un FAIT par (morceau, source, original) : Genius et WhoSampled sont des pairs
(décision utilisateur 2026-12-31). Une relecture d'une source REMPLACE ses
propres lignes (comme le scrape Genius remplace ses crédits) ; les lignes des
autres sources ne sont jamais touchées. L'accord inter-sources (qui confirme
quoi) et la matérialisation vers `relationships` se calculent ailleurs (commit
suivant) : ce dépôt ne fait qu'écrire et lire les faits.
"""

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.utils.logger import get_logger

logger = get_logger(__name__)

#: Types portés par la table — jamais cover_of / remix_of / version_of, qui
#: restent dans `relationships` (héritage de versions).
TYPES_SAMPLE = ("samples", "interpolates")

#: (Re)matérialise `track_samples` depuis les samples/interpolations déjà posés
#: dans `relationships` (source `genius`, ou `manual` si posée à la main). Copie
#: historique inline dans la migration e79 ; `INSERT OR IGNORE` = idempotent.
SQL_BACKFILL_SAMPLES = (
    "INSERT OR IGNORE INTO track_samples "
    "(track_id, type, source, sampled_title, sampled_artist, sampled_year, "
    " sampled_track_id, sampled_url, created_at, updated_at) "
    "SELECT t.id, json_extract(r.value, '$.type'), "
    "       CASE WHEN json_extract(r.value, '$.origine') = 'manuel' "
    "            THEN 'manual' ELSE 'genius' END, "
    "       json_extract(r.value, '$.title'), json_extract(r.value, '$.artist'), "
    "       json_extract(r.value, '$.year'), json_extract(r.value, '$.track_id'), "
    "       json_extract(r.value, '$.url'), CURRENT_TIMESTAMP, CURRENT_TIMESTAMP "
    "FROM tracks t, json_each("
    "       CASE WHEN json_valid(t.relationships) THEN t.relationships END) r "
    "WHERE json_extract(r.value, '$.type') IN ('samples', 'interpolates')"
)

#: Colonnes écrites pour une ligne de sample (hors id et track_id / source / dates).
_CHAMPS = (
    "type",
    "element",
    "sampled_track_id",
    "sampled_title",
    "sampled_artist",
    "sampled_year",
    "sampled_url",
    "minutage_morceau",
    "minutage_original",
)


class DepotSamples:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    def record_samples(self, track_id: int, source: str, samples: list[dict]) -> bool:
        """Remplace les samples de CETTE source pour la fiche par `samples`.

        Chaque dict porte au moins `type` (dans `TYPES_SAMPLE`) ; les autres champs
        de `_CHAMPS` sont facultatifs. Par `_ecrire`/`_toucher` : la fiche est
        recalculée au commit (la matérialisation de `relationships` s'y branchera).
        Une liste vide efface simplement les lignes de la source (elle a répondu
        « aucun »)."""
        maintenant = datetime.now()
        try:
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                conn.execute(
                    text("DELETE FROM track_samples WHERE track_id = :t AND source = :s"),
                    {"t": track_id, "s": source},
                )
                for s in samples:
                    if s.get("type") not in TYPES_SAMPLE:
                        continue
                    params = {c: s.get(c) for c in _CHAMPS}
                    params.update({"track_id": track_id, "source": source, "now": maintenant})
                    conn.execute(
                        text(
                            "INSERT OR IGNORE INTO track_samples "
                            "(track_id, source, type, element, sampled_track_id, "
                            " sampled_title, sampled_artist, sampled_year, sampled_url, "
                            " minutage_morceau, minutage_original, created_at, updated_at) "
                            "VALUES (:track_id, :source, :type, :element, :sampled_track_id, "
                            " :sampled_title, :sampled_artist, :sampled_year, :sampled_url, "
                            " :minutage_morceau, :minutage_original, :now, :now)"
                        ),
                        params,
                    )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_samples({track_id}, {source}): {e}")
            return False

    def get_track_samples(self, track_id: int) -> list[dict]:
        """Les samples de la fiche, toutes sources, triés par id (lecture seule)."""
        with self.engine.connect() as conn:
            lignes = (
                conn.execute(
                    text(
                        "SELECT id, track_id, source, type, element, sampled_track_id, "
                        "sampled_title, sampled_artist, sampled_year, sampled_url, "
                        "minutage_morceau, minutage_original FROM track_samples "
                        "WHERE track_id = :t ORDER BY id"
                    ),
                    {"t": track_id},
                )
                .mappings()
                .all()
            )
        return [dict(ligne) for ligne in lignes]
