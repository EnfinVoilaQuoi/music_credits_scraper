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
        """Remplace les samples de CETTE source pour l'ENREGISTREMENT par `samples`.

        Un sample est un fait de l'enregistrement (même page Genius → toutes les
        lignes sœurs) : l'écriture vaut pour la fiche ET ses jumelles de page, comme
        `record_relationships`. Sans page Genius, il reste propre à la ligne (les
        relations d'une fiche sans page viennent de l'original chez chaque artiste).

        Chaque dict porte au moins `type` (dans `TYPES_SAMPLE`) ; les autres champs
        de `_CHAMPS` sont facultatifs. Par `_ecrire`/`_toucher` : la fiche (et ses
        sœurs) est recalculée au commit, où la matérialisation de `relationships`
        se branche. Une liste vide efface les lignes de la source (réponse « aucun »)."""
        from src.utils.track_soeurs import ids_soeurs

        try:
            with self._ecrire() as conn:
                gid = conn.execute(
                    text("SELECT genius_id FROM tracks WHERE id = :t"), {"t": track_id}
                ).scalar()
                famille = [track_id, *(ids_soeurs(conn, track_id, gid)[0] if gid else [])]
                self._ecrire_samples_source(conn, famille, source, samples)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_samples({track_id}, {source}): {e}")
            return False

    def _ecrire_samples_source(
        self, conn, famille: list[int], source: str, samples: list[dict], *, remplacer: bool = True
    ) -> None:
        """Dans la transaction `conn` : pose les `samples` de `source` pour toute
        la `famille` (chaque fiche touchée pour le recalcul). `remplacer` (défaut)
        efface d'abord les lignes de la source — une relecture remplace les
        siennes ; `remplacer=False` ajoute seulement (samples manuels d'une
        correction, via `record_relationships`). Partagé par `record_samples`."""
        maintenant = datetime.now()
        lignes = [s for s in samples if s.get("type") in TYPES_SAMPLE]
        for tid in famille:
            self._toucher(conn, tid)
            if remplacer:
                conn.execute(
                    text("DELETE FROM track_samples WHERE track_id = :t AND source = :s"),
                    {"t": tid, "s": source},
                )
            for s in lignes:
                params = {c: s.get(c) for c in _CHAMPS}
                params.update({"track_id": tid, "source": source, "now": maintenant})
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

    def _materialiser_samples_en_base(self, conn, track_id: int) -> None:
        """Réécrit la part samples/interpolations de `relationships` depuis
        `track_samples` (flip 2b) ; le reste (reprise, remix, traduction…) est
        laissé tel quel. Appelée par `_rematerialiser_fiche`, donc à chaque
        écriture touchant la fiche — idempotent."""
        import json

        from src.utils.samples_materialisation import materialiser_relations
        from src.utils.track_soeurs import serialiser_relations

        brut = conn.execute(
            text("SELECT relationships FROM tracks WHERE id = :t"), {"t": track_id}
        ).scalar()
        try:
            relations = json.loads(brut) if brut else []
        except (TypeError, ValueError):
            relations = []
        lignes = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT source, type, element, sampled_track_id, sampled_title, "
                    "sampled_artist, sampled_year, sampled_url FROM track_samples "
                    "WHERE track_id = :t"
                ),
                {"t": track_id},
            ).mappings()
        ]
        nouvelles = serialiser_relations(materialiser_relations(relations, lignes))
        # Ne pose pas « [] » là où la colonne est NULL, mais écrit tout changement.
        if nouvelles != (brut or "[]"):
            conn.execute(
                text("UPDATE tracks SET relationships = :r WHERE id = :t"),
                {"r": nouvelles, "t": track_id},
            )

    def get_artist_samples(self, artist_id: int) -> dict[int, list[dict]]:
        """Tous les samples de l'artiste, par fiche (lecture seule) — le contexte
        du panneau (`Contexte.samples`) le lit une fois. Une requête, jointe sur
        `tracks` ; l'ordre suit la fiche puis l'id (déterministe)."""
        par_fiche: dict[int, list[dict]] = {}
        with self.engine.connect() as conn:
            for ligne in (
                conn.execute(
                    text(
                        "SELECT ts.track_id, ts.source, ts.type, ts.element, "
                        "ts.sampled_track_id, ts.sampled_title, ts.sampled_artist, "
                        "ts.sampled_year, ts.sampled_url FROM track_samples ts "
                        "JOIN tracks t ON t.id = ts.track_id "
                        "WHERE t.artist_id = :a ORDER BY ts.track_id, ts.id"
                    ),
                    {"a": artist_id},
                )
                .mappings()
                .all()
            ):
                par_fiche.setdefault(ligne["track_id"], []).append(dict(ligne))
        return par_fiche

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
