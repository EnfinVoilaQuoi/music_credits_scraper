"""Ce qu'une source dit d'une parution : Apple, Spotify, MusicBrainz, code-barres, live."""

from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.utils.codes_barres import cle_upc
from src.utils.logger import get_logger

logger = get_logger(__name__)


class DepotParutionsSources:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    def etat_parution_apple(self, release_id: int) -> tuple[str | None, Any]:
        """`(collectionId Apple rattaché ou None, date de la dernière recherche
        par code-barres ou None)` d'une parution (e56)."""
        with self.engine.connect() as conn:
            collection = conn.execute(
                text(
                    "SELECT external_id FROM release_identifiers "
                    "WHERE release_id = :r AND source = 'apple_music' LIMIT 1"
                ),
                {"r": release_id},
            ).scalar()
            vu = conn.execute(
                text("SELECT apple_checked_at FROM releases WHERE id = :r"), {"r": release_id}
            ).scalar()
        return (str(collection) if collection is not None else None), vu

    def noter_parution_apple(
        self, release_id: int, artist_id: int, collection_id: str | int | None
    ) -> None:
        """Une recherche Apple par code-barres a RÉPONDU : datée ; l'album
        trouvé devient un identifiant de la parution (les fiches iTunes de ses
        pistes la rejoignent alors par `_release_par_identifiant`)."""
        now = datetime.now()
        with self.engine.begin() as conn:
            conn.execute(
                text("UPDATE releases SET apple_checked_at = :now WHERE id = :r"),
                {"now": now, "r": release_id},
            )
            if collection_id is not None:
                conn.execute(
                    text(
                        "INSERT OR IGNORE INTO release_identifiers "
                        "(release_id, artist_id, source, external_id, created_at) "
                        "VALUES (:r, :a, 'apple_music', :ext, :now)"
                    ),
                    {"r": release_id, "a": artist_id, "ext": str(collection_id), "now": now},
                )

    def oublier_parution_apple(self, release_id: int, collection_id: str | int) -> bool:
        """Défait un rattachement Apple jugé faux (geste humain) : l'album
        Apple n'est plus un identifiant de la parution, la date du constat
        reste (pas redemandé avant expiration). Les liens déjà posés par cet
        identifiant se défont à part (`unlink_track_from_release`). Rend True
        si l'identifiant était là. Le retrait se REFUSE (nature `album_apple`,
        par disque Deezer) : sans refus, la recherche par code-barres suivante
        le reposait (SCH « Loup noir », défait le 30/10, revenu le 14/11)."""
        from src.utils.corrections_fiches import memoriser_album_apple_refuse

        with self.engine.begin() as conn:
            retire = (
                conn.execute(
                    text(
                        "DELETE FROM release_identifiers WHERE release_id = :r "
                        "AND source = 'apple_music' AND external_id = :ext"
                    ),
                    {"r": release_id, "ext": str(collection_id)},
                ).rowcount
                > 0
            )
            parution = conn.execute(
                text(
                    "SELECT a.name, r.deezer_album_id, r.title FROM releases r "
                    "JOIN artists a ON a.id = r.artist_id WHERE r.id = :r"
                ),
                {"r": release_id},
            ).first()
        if parution is not None and parution[1] is not None:
            memoriser_album_apple_refuse(parution[0], parution[1], collection_id, parution[2])
        return retire

    def etat_parution_spotify(self, release_id: int) -> tuple[str | None, Any]:
        """`(ID d'album Spotify de la parution ou None, date de la dernière
        recherche MusicBrainz ou None)` (e57). L'album Spotify est un
        identifiant `spotify_web`, la source des parutions Spotify."""
        with self.engine.connect() as conn:
            album = conn.execute(
                text(
                    "SELECT external_id FROM release_identifiers "
                    "WHERE release_id = :r AND source = 'spotify_web' LIMIT 1"
                ),
                {"r": release_id},
            ).scalar()
            vu = conn.execute(
                text("SELECT mb_checked_at FROM releases WHERE id = :r"), {"r": release_id}
            ).scalar()
        return (str(album) if album is not None else None), vu

    def parutions_sans_musicbrainz(self, artiste: str | None = None) -> list[dict]:
        """Les parutions à album Deezer que MusicBrainz n'a jamais jugées (ni
        `mb_checked_at`, ni `mb_live`) : `[{id, artist_id, artiste, title, upc,
        deezer_album_id}]`, par artiste puis parution
        (`scripts/completer_parutions_musicbrainz.py`)."""
        sql = (
            "SELECT r.id, r.artist_id, a.name AS artiste, r.title, r.upc, r.deezer_album_id "
            "FROM releases r JOIN artists a ON a.id = r.artist_id "
            "WHERE r.deezer_album_id IS NOT NULL "
            "AND r.mb_checked_at IS NULL AND r.mb_live IS NULL"
        )
        params: dict = {}
        if artiste:
            sql += " AND a.name = :nom"
            params["nom"] = artiste
        with self.engine.connect() as conn:
            lignes = conn.execute(text(sql + " ORDER BY a.name, r.id"), params).mappings()
            return [dict(r) for r in lignes]

    def poser_upc_parution(self, release_id: int, upc: str) -> bool:
        """Pose le code-barres d'une parution qui n'en a pas (lu chez Deezer).
        Une parution qui en a un le garde : un code-barres ne se remplace pas.
        Rend True si la ligne a changé."""
        if not cle_upc(upc):
            return False
        with self.engine.begin() as conn:
            return bool(
                conn.execute(
                    text(
                        "UPDATE releases SET upc = :u, updated_at = :now "
                        "WHERE id = :r AND upc IS NULL"
                    ),
                    {"u": str(upc), "r": release_id, "now": datetime.now()},
                ).rowcount
            )

    def noter_parution_musicbrainz(
        self,
        release_id: int,
        artist_id: int,
        spotify_album_id: str | None,
        live: bool | None = None,
    ) -> None:
        """Une recherche MusicBrainz par code-barres a RÉPONDU : datée ; l'album
        Spotify retenu (garde : lien Deezer = notre album) devient un
        identifiant `spotify_web` de la parution ; `live` (e64) dit si son
        release-group est un album live (None : rien de connu, rien d'écrit)."""
        now = datetime.now()
        with self.engine.begin() as conn:
            conn.execute(
                text("UPDATE releases SET mb_checked_at = :now WHERE id = :r"),
                {"now": now, "r": release_id},
            )
            if live is not None:
                conn.execute(
                    text("UPDATE releases SET mb_live = :l WHERE id = :r"),
                    {"l": bool(live), "r": release_id},
                )
            if spotify_album_id:
                conn.execute(
                    text(
                        "INSERT OR IGNORE INTO release_identifiers "
                        "(release_id, artist_id, source, external_id, created_at) "
                        "VALUES (:r, :a, 'spotify_web', :ext, :now)"
                    ),
                    {"r": release_id, "a": artist_id, "ext": str(spotify_album_id), "now": now},
                )

    def get_release_id_for_deezer_album(self, artist_id: int, deezer_album_id: int) -> int | None:
        try:
            with self.engine.connect() as conn:
                row = conn.execute(
                    text(
                        "SELECT release_id FROM release_identifiers WHERE artist_id = :aid "
                        "AND source = 'deezer' AND external_id = :ext"
                    ),
                    {"aid": artist_id, "ext": str(int(deezer_album_id))},
                ).first()
            return int(row[0]) if row else None
        except SQLAlchemyError as e:
            logger.error(
                f"Erreur get_release_id_for_deezer_album({artist_id}, {deezer_album_id}): {e}"
            )
            return None

    def albums_deezer_live(self) -> set[int]:
        """Les albums Deezer dont la parution est LIVE selon MusicBrainz
        (`releases.mb_live`, e64), tous artistes."""
        with self.engine.connect() as conn:
            lignes = conn.execute(
                text(
                    "SELECT r.deezer_album_id FROM releases r WHERE r.mb_live = 1 "
                    "AND r.deezer_album_id IS NOT NULL "
                    "UNION SELECT CAST(i.external_id AS INTEGER) FROM release_identifiers i "
                    "JOIN releases r ON r.id = i.release_id "
                    "WHERE r.mb_live = 1 AND i.source = 'deezer'"
                )
            ).scalars()
            return {int(x) for x in lignes if x is not None}

    def marquer_parutions_live(self, lives: dict[int, bool]) -> int:
        """Pose `releases.mb_live` (e64) `{release_id: live}` — ce que
        MusicBrainz dit du release-group, relu dans le brut
        (`scripts/marquer_parutions_live.py`). Ne date rien (`mb_checked_at`
        reste la recherche de l'album Spotify). Rend le nombre de lignes changées."""
        n = 0
        with self.engine.begin() as conn:
            for release_id, live in lives.items():
                n += conn.execute(
                    text(
                        "UPDATE releases SET mb_live = :l WHERE id = :r "
                        "AND (mb_live IS NULL OR mb_live != :l)"
                    ),
                    {"l": bool(live), "r": release_id},
                ).rowcount
        return n

    def corriger_dates_de_parutions(self, dates: dict[int, str]) -> int:
        """Remplace `releases.release_date` `{release_id: date}` — la seule voie
        qui RAJEUNIT une parution (`_complete_release` garde la plus ancienne date
        vue). Le juge est `utils.dates_parutions.date_juste`. Rend le nombre de
        lignes changées."""
        n = 0
        with self.engine.begin() as conn:
            for release_id, date in dates.items():
                n += conn.execute(
                    text("UPDATE releases SET release_date = :d, updated_at = :now WHERE id = :r"),
                    {"d": date, "now": datetime.now(), "r": release_id},
                ).rowcount
        return n

    def parutions_pour_live(self) -> list[dict]:
        """Les parutions et ce qui désigne leur code-barres : `[{id, upc,
        deezer_album_ids, mb_live}]` (`utils.parutions_live`)."""
        with self.engine.connect() as conn:
            lignes = conn.execute(
                text("SELECT id, upc, deezer_album_id, mb_live FROM releases ORDER BY id")
            ).mappings()
            parutions = {
                r["id"]: {
                    "id": r["id"],
                    "upc": r["upc"],
                    "deezer_album_ids": (
                        {int(r["deezer_album_id"])} if r["deezer_album_id"] else set()
                    ),
                    "mb_live": r["mb_live"],
                }
                for r in lignes
            }
            for rid, ext in conn.execute(
                text(
                    "SELECT release_id, external_id FROM release_identifiers WHERE source = 'deezer'"
                )
            ):
                if rid in parutions and str(ext).isdigit():
                    parutions[rid]["deezer_album_ids"].add(int(ext))
        return list(parutions.values())

    def parution_live(self, release_id: int) -> bool:
        """La parution est-elle un album live selon MusicBrainz (e64) ?"""
        with self.engine.connect() as conn:
            return bool(
                conn.execute(
                    text("SELECT mb_live FROM releases WHERE id = :r"), {"r": release_id}
                ).scalar()
            )
