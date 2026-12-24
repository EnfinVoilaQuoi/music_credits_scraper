"""Éditions d'une fiche (`track_editions`)."""

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.utils.logger import get_logger
from src.utils.title_matching import cle_album
from src.utils.track_soeurs import effacer_chez_les_soeurs
from src.utils.version_descriptors import titre_generique

logger = get_logger(__name__)


class DepotEditions:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    # ──────────────────────────────────────────────────────────────────────────
    # Éditions de diffusion d'un morceau (table `track_editions`, e37)
    # ──────────────────────────────────────────────────────────────────────────

    _COLONNES_EDITION = (
        "title",
        "source",
        "duration",
        "spotify_id",
        "deezer_id",
        "isrc",
        "genius_id",
    )

    def titres_des_fiches(self, artist_id: int) -> list[tuple[int, str]]:
        """`[(id, titre)]` des fiches de l'artiste (gate d'identité Spotify)."""
        with self.engine.connect() as conn:
            return [
                (i, t)
                for i, t in conn.execute(
                    text("SELECT id, title FROM tracks WHERE artist_id = :a"), {"a": artist_id}
                )
            ]

    def ids_spotify_du_disque(self, artist_id: int, album: str) -> list[str]:
        """IDs Spotify (principaux) des fiches de l'artiste rangées sur ce disque,
        hors titres GÉNÉRIQUES — eux-mêmes à prouver (gate d'identité Spotify,
        preuve par la pochette). Comparaison par `cle_album`."""
        cle = cle_album(album)
        with self.engine.connect() as conn:
            lignes = conn.execute(
                text(
                    "SELECT title, album, spotify_id FROM tracks WHERE artist_id = :a "
                    "AND spotify_id IS NOT NULL AND spotify_id != '' AND album IS NOT NULL "
                    "ORDER BY id"
                ),
                {"a": artist_id},
            ).all()
        return [
            sid
            for titre, disque, sid in lignes
            if cle_album(disque) == cle and not titre_generique(titre or "")
        ]

    def durees_observees_des_fiches(self, ids) -> dict[int, dict[str, float]]:
        """`{id: {source: durée}}` observées des fiches `ids` (garde « titre +
        année nue », `titre_annee` : la durée indépendante d'une jumelle)."""
        ids = [int(i) for i in ids if i is not None]
        if not ids:
            return {}
        marques = ", ".join(f":t{n}" for n in range(len(ids)))
        durees: dict[int, dict[str, float]] = {}
        with self.engine.connect() as conn:
            for tid, source, valeur in conn.execute(
                text(
                    "SELECT track_id, source, value FROM observations "
                    f"WHERE field = 'duration' AND track_id IN ({marques})"
                ),
                {f"t{n}": tid for n, tid in enumerate(ids)},
            ):
                try:
                    durees.setdefault(tid, {})[source] = float(valeur)
                except (TypeError, ValueError):
                    continue
        return durees

    def titres_des_fiches_propres(self, artist_id: int) -> list[tuple[int, str]]:
        """`[(id, titre)]` des fiches PROPRES de l'artiste — ni ligne d'invité,
        ni rôle secondaire (gate d'identité Spotify, `sienne_homonyme`)."""
        with self.engine.connect() as conn:
            return [
                (i, t)
                for i, t in conn.execute(
                    text(
                        "SELECT id, title FROM tracks WHERE artist_id = :a "
                        "AND COALESCE(is_featuring, 0) = 0 AND secondary_role IS NULL"
                    ),
                    {"a": artist_id},
                )
            ]

    def record_track_edition(self, track_id: int, label: str, **champs) -> bool:
        """Enregistre une édition de diffusion (« Radio Edit ») du morceau.

        ADDITIF, comme `record_track_videos` : une ligne par (morceau, libellé) ;
        une seconde source COMPLÈTE ce que la première n'avait pas (Kworb donne
        l'ID Spotify, Deezer la durée et l'ISRC), jamais ne remplace.

        Par `_ecrire` (2026-10-29) : la durée d'une édition entre dans le
        verdict de la durée (`_durees_editions`), et l'édition rejoint les
        lignes sœurs en fin de transaction (`unir_editions`)."""
        try:
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                self._noter_edition(conn, track_id, label, champs)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_track_edition({track_id}, {label}): {e}")
            return False

    def _noter_edition(self, conn, track_id: int, label: str, champs: dict) -> None:
        """L'écriture de `record_track_edition`, dans la transaction de l'appelant
        (une fusion note l'édition absorbée dans la sienne)."""
        valeurs = {k: v for k, v in champs.items() if k in self._COLONNES_EDITION and v is not None}
        ligne = (
            conn.execute(
                text("SELECT * FROM track_editions WHERE track_id = :t AND label = :l"),
                {"t": track_id, "l": label},
            )
            .mappings()
            .first()
        )
        if ligne is None:
            cols = ", ".join(["track_id", "label", "created_at", *valeurs])
            params = ", ".join([":track_id", ":label", ":now", *(f":{k}" for k in valeurs)])
            conn.execute(
                text(f"INSERT INTO track_editions ({cols}) VALUES ({params})"),
                {"track_id": track_id, "label": label, "now": datetime.now(), **valeurs},
            )
            return
        manquants = {k: v for k, v in valeurs.items() if ligne[k] in (None, "")}
        if manquants:
            sets = ", ".join(f"{k} = :{k}" for k in manquants)
            conn.execute(
                text(f"UPDATE track_editions SET {sets} WHERE id = :id"),
                {"id": ligne["id"], **manquants},
            )

    def deplacer_edition(self, de_track_id: int, label: str, vers_track_id: int) -> bool:
        """Rend une édition notée sur la mauvaise fiche à celle dont elle est
        l'édition (« Suzy (Version radio) » notée sur la démo « Suzy » au lieu
        de « Suzy 2003 », 2026-10-27). Refuse si la fiche visée a déjà une
        édition de ce libellé (rien ne s'écrase). Les durées d'édition entrent
        dans le verdict de la durée : les deux fiches sont recalculées."""
        try:
            with self._ecrire() as conn:
                if conn.execute(
                    text("SELECT 1 FROM track_editions WHERE track_id = :t AND label = :l"),
                    {"t": vers_track_id, "l": label},
                ).first():
                    return False
                deplacees = conn.execute(
                    text(
                        "UPDATE track_editions SET track_id = :vers "
                        "WHERE track_id = :de AND label = :l"
                    ),
                    {"vers": vers_track_id, "de": de_track_id, "l": label},
                ).rowcount
                if deplacees:
                    # Les sœurs de la fiche quittée la portaient aussi (union
                    # des éditions) : elle part de chez elles, sinon l'union de
                    # fin de transaction la rendrait. Celles de la fiche visée
                    # la reçoivent par cette union.
                    def retirer(jumelle):
                        if jumelle != vers_track_id:
                            conn.execute(
                                text(
                                    "DELETE FROM track_editions WHERE track_id = :t AND label = :l"
                                ),
                                {"t": jumelle, "l": label},
                            )

                    effacer_chez_les_soeurs(conn, de_track_id, retirer)
                    self._toucher(conn, de_track_id)
                    self._toucher(conn, vers_track_id)
                return bool(deplacees)
        except SQLAlchemyError as e:
            logger.error(f"Erreur deplacer_edition({de_track_id}, {label}, {vers_track_id}): {e}")
            return False

    def retirer_edition(self, track_id: int, label: str) -> bool:
        """Retire une édition notée à tort sur la fiche — deux pages Deezer de
        #12092 posées en « autre édition » sur « La Gamberge - Live 2006 »
        (#8199) par une règle du panneau, 2026-10-26. Sa durée entrait dans le
        verdict de la durée : la fiche est recalculée. Rend True si une ligne
        est partie. L'édition part aussi de chez les lignes SŒURS : l'union des
        éditions de fin de transaction la rendrait (2026-10-29)."""
        try:
            with self._ecrire() as conn:

                def retirer(tid):
                    return conn.execute(
                        text("DELETE FROM track_editions WHERE track_id = :t AND label = :l"),
                        {"t": tid, "l": label},
                    ).rowcount

                retirees = retirer(track_id)
                if retirees:
                    effacer_chez_les_soeurs(conn, track_id, retirer)
                    self._toucher(conn, track_id)
                return bool(retirees)
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_edition({track_id}, {label}): {e}")
            return False

    def fiches_portant_page_deezer(self, artist_id: int, deezer_id: int) -> set[int]:
        """Les fiches de l'artiste qui portent cette page Deezer, en ID
        principal ou en ÉDITION (`track_editions`) — la règle R3 des liens
        Deezer (2026-10-27) : une page déjà à une fiche n'est pas rattachée à
        une autre."""
        try:
            with self.engine.connect() as conn:
                return {
                    int(tid)
                    for (tid,) in conn.execute(
                        text(
                            "SELECT id FROM tracks WHERE artist_id = :a AND deezer_id = :d "
                            "UNION SELECT e.track_id FROM track_editions e "
                            "JOIN tracks t ON t.id = e.track_id "
                            "WHERE t.artist_id = :a AND e.deezer_id = :d"
                        ),
                        {"a": artist_id, "d": int(deezer_id)},
                    )
                }
        except SQLAlchemyError as e:
            logger.error(f"Erreur fiches_portant_page_deezer({artist_id}, {deezer_id}): {e}")
            return set()

    def get_artist_edition_durations(self, artist_id: int) -> dict[int, tuple[int, ...]]:
        """`{track_id: (durées des éditions connues)}` des fiches de l'artiste."""
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT e.track_id, e.duration FROM track_editions e "
                        "JOIN tracks t ON t.id = e.track_id "
                        "WHERE t.artist_id = :a AND e.duration IS NOT NULL"
                    ),
                    {"a": artist_id},
                ).fetchall()
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_artist_edition_durations({artist_id}): {e}")
            return {}
        durees: dict[int, list[int]] = {}
        for tid, d in rows:
            durees.setdefault(tid, []).append(int(d))
        return {tid: tuple(v) for tid, v in durees.items()}

    def get_artist_edition_deezer_ids(self, artist_id: int) -> frozenset[int]:
        """Les ID Deezer notés en ÉDITION d'une fiche de l'artiste (`track_editions`)."""
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT e.deezer_id FROM track_editions e "
                        "JOIN tracks t ON t.id = e.track_id "
                        "WHERE t.artist_id = :a AND e.deezer_id IS NOT NULL"
                    ),
                    {"a": artist_id},
                ).fetchall()
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_artist_edition_deezer_ids({artist_id}): {e}")
            return frozenset()
        return frozenset(int(d) for (d,) in rows)

    def pages_deezer_rattachees(self, artist_id: int) -> frozenset[int]:
        """Les pages Deezer déjà rattachées à une PARUTION d'une fiche de
        l'artiste, ou d'une fiche d'un MEMBRE de la formation par l'ISRC.

        L'ID principal et les éditions ne les retiennent pas toutes : une
        édition a pour clé (fiche, libellé), et trois pages d'*The Marshall
        Mathers LP* portent le même — la troisième se perdait, « Steve Berman »
        ressortait absent et se rattachait à chaque run (13 fois, 2026-12-23).
        Chez un membre, seule la preuve `isrc` compte : c'est celle que pose
        `revue_actions._rattacher_aux_fiches_des_membres` (IAM, *Monde N.YC*)."""
        membres = [
            int(r.related_artist_id)
            for r in self.get_artist_relations(artist_id)
            if r.kind == "has_member" and r.related_artist_id is not None
        ]
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT DISTINCT s.external_track_id FROM release_track_sources s "
                        "JOIN release_tracks rt ON rt.id = s.release_track_id "
                        "JOIN tracks t ON t.id = rt.track_id "
                        "WHERE s.source = 'deezer' AND s.external_track_id IS NOT NULL "
                        "AND (t.artist_id = :a OR (s.matched_by = 'isrc' AND t.artist_id IN "
                        f"({', '.join(map(str, membres)) or 'NULL'})))"
                    ),
                    {"a": artist_id},
                ).scalars()
                return frozenset(int(d) for d in rows)
        except SQLAlchemyError as e:
            logger.error(f"Erreur pages_deezer_rattachees({artist_id}): {e}")
            return frozenset()

    def get_artist_edition_isrcs(self, artist_id: int) -> dict[int, dict[str, str]]:
        """`{track_id: {libellé: ISRC}}` des éditions à ISRC des fiches de l'artiste."""
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT e.track_id, e.label, e.isrc FROM track_editions e "
                        "JOIN tracks t ON t.id = e.track_id "
                        "WHERE t.artist_id = :a AND e.isrc IS NOT NULL AND e.isrc != ''"
                    ),
                    {"a": artist_id},
                ).fetchall()
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_artist_edition_isrcs({artist_id}): {e}")
            return {}
        isrcs: dict[int, dict[str, str]] = {}
        for tid, label, isrc in rows:
            isrcs.setdefault(tid, {})[label] = isrc.strip().upper()
        return isrcs

    def get_track_editions(self, track_id: int) -> list[dict]:
        try:
            with self.engine.connect() as conn:
                return [
                    dict(r)
                    for r in conn.execute(
                        text(
                            "SELECT label, title, source, duration, spotify_id, deezer_id, isrc, "
                            "genius_id FROM track_editions WHERE track_id = :t ORDER BY label"
                        ),
                        {"t": track_id},
                    ).mappings()
                ]
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_track_editions({track_id}): {e}")
            return []

    def get_artist_edition_genius_ids(self, artist_id: int) -> set[int]:
        """Pages Genius absorbées comme ÉDITIONS par les fiches de l'artiste :
        l'import discographie ne les recrée pas."""
        try:
            with self.engine.connect() as conn:
                return {
                    int(g)
                    for (g,) in conn.execute(
                        text(
                            "SELECT e.genius_id FROM track_editions e JOIN tracks t "
                            "ON t.id = e.track_id WHERE t.artist_id = :a "
                            "AND e.genius_id IS NOT NULL"
                        ),
                        {"a": artist_id},
                    )
                }
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_artist_edition_genius_ids({artist_id}): {e}")
            return set()
