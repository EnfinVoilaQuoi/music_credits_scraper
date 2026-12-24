"""Retirer les mesures d'une source, ou héritées d'une autre version."""

from datetime import datetime

from sqlalchemy import text, update
from sqlalchemy.exc import SQLAlchemyError

from src.persistence.schema import tracks
from src.utils.logger import get_logger
from src.utils.track_soeurs import effacer_chez_les_soeurs

logger = get_logger(__name__)


class DepotMesures:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    def retirer_mesures_songbpm(
        self,
        track_id: int,
        retirees: list | None = None,
        source: str = "songbpm",
        champs: tuple[str, ...] | None = None,
    ) -> int:
        """Retire tout ce que SongBPM a dit d'une fiche (BPM, tonalité, durée…)
        et ré-arbitre la durée — quand la page SongBPM était celle d'une AUTRE
        version (2026-09-26 : « Intro (A2) » prenait le « Intro » de Booba venu,
        « Blues (Live at AK Studios) » les valeurs de « Blues »). Les colonnes
        audio se lisent des observations : les retirer suffit. Appliqué aux
        lignes SŒURS (observations partagées). Rend le nombre retiré ;
        `retirees` reçoit les lignes (correction rétablissable, comme
        `retirer_lrc`). `source` : `getsongbpm` pour les mesures GetSongBPM
        (2026-10-29 : mêmes lignes sœurs, même ré-arbitrage). `champs` : ces
        seuls champs (la DURÉE d'une coupe du morceau — « Extrait ULTRA » a le
        tempo de la page, pas sa durée, décision utilisateur 2026-10-30)."""
        if source not in ("songbpm", "getsongbpm"):
            raise ValueError(f"source de mesures inconnue : {source!r}")
        if champs is not None and (not champs or not all(c.isidentifier() for c in champs)):
            raise ValueError(f"champs de mesures invalides : {champs!r}")
        # Liste FERMÉE de champs (identifiants vérifiés) : liés un par un.
        filtre = ""
        params_champs: dict = {}
        if champs is not None:
            params_champs = {f"c{i}": c for i, c in enumerate(champs)}
            filtre = f" AND field IN ({', '.join(':' + k for k in params_champs)})"
        total = [0]
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def retirer(tid: int) -> None:
                    if retirees is not None:
                        retirees.extend(
                            {
                                "track_id": tid,
                                "field": o.field,
                                "source": source,
                                "value": o.value,
                                "confidence": o.confidence,
                                "seen_at": str(o.seen_at) if o.seen_at else None,
                            }
                            for o in conn.execute(
                                text(
                                    "SELECT field, value, confidence, seen_at FROM observations "
                                    "WHERE track_id = :id AND source = :s" + filtre
                                ),
                                {"id": tid, "s": source, **params_champs},
                            ).all()
                        )
                    total[0] += conn.execute(
                        text(
                            "DELETE FROM observations WHERE track_id = :id AND source = :s" + filtre
                        ),
                        {"id": tid, "s": source, **params_champs},
                    ).rowcount
                    self._ecrire_colonnes_discographie(
                        conn, tid, self._arbitrer_discographie(conn, tid, ["duration"])
                    )

                retirer(track_id)
                effacer_chez_les_soeurs(conn, track_id, retirer)
            return total[0]
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_mesures_songbpm({track_id}): {e}")
            return 0

    def retirer_mesures_source(
        self, track_id: int, source: str, champs=("bpm", "key", "mode")
    ) -> int:
        """Retire ce qu'UNE source a mesuré (BPM, tonalité…), sœurs comprises —
        pour trancher un désaccord depuis le panneau « À trancher »
        (2026-09-27). Les colonnes audio se lisent des observations : les
        retirer suffit ; `duration` est ré-arbitrée si elle est visée."""
        if source in ("manual",):
            raise ValueError("une saisie manuelle se corrige à la main, pas par retrait")
        total = [0]
        marqueurs = ", ".join(f":c{i}" for i in range(len(champs)))
        params_champs = {f"c{i}": c for i, c in enumerate(champs)}
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def retirer(tid: int) -> None:
                    total[0] += conn.execute(
                        text(
                            "DELETE FROM observations WHERE track_id = :id "
                            f"AND source = :src AND field IN ({marqueurs})"
                        ),
                        {"id": tid, "src": source, **params_champs},
                    ).rowcount
                    if "duration" in champs:
                        self._ecrire_colonnes_discographie(
                            conn, tid, self._arbitrer_discographie(conn, tid, ["duration"])
                        )
                    if "spotify_streams" in champs:
                        # Même règle que `clear_track_spotify_id` : sans
                        # observation restante, la colonne est VIDÉE (sinon
                        # elle garderait le compteur d'un autre morceau).
                        valeurs = self._arbitrer_streams(conn, tid) or {
                            "spotify_streams": None,
                            "spotify_streams_updated": None,
                        }
                        if source == "kworb":
                            valeurs["spotify_daily_streams"] = None
                        conn.execute(update(tracks).where(tracks.c.id == tid).values(**valeurs))

                retirer(track_id)
                effacer_chez_les_soeurs(conn, track_id, retirer)
            return total[0]
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_mesures_source({track_id}, {source}): {e}")
            return 0

    def retirer_mesures_heritees(self, track_id: int) -> int:
        """Retire le BPM et la tonalité HÉRITÉS d'une fiche (observations
        `heritage`), sœurs comprises — quand la famille ne les héritait pas (une
        a cappella n'a pas de beat, 2026-09-27). Les colonnes audio se lisent des
        observations : les retirer suffit. Rend le nombre retiré."""
        total = [0]
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def retirer(tid: int) -> None:
                    total[0] += conn.execute(
                        text(
                            "DELETE FROM observations WHERE track_id = :id "
                            "AND source = 'heritage' AND field IN ('bpm', 'key', 'mode')"
                        ),
                        {"id": tid},
                    ).rowcount

                retirer(track_id)
                effacer_chez_les_soeurs(conn, track_id, retirer)
            return total[0]
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_mesures_heritees({track_id}): {e}")
            return 0

    def retirer_heritage(
        self,
        track_id: int,
        *,
        garder_ecriture: bool,
        garder_paroles: bool = False,
        garder_credits: bool = False,
    ) -> tuple[int, bool]:
        """Retire ce qu'une fiche a HÉRITÉ à tort de son original, sœurs
        comprises : les crédits `source='heritage'` (sauf l'écriture si
        `garder_ecriture`) et des paroles `heritage:<id>`. Décision utilisateur
        2026-09-28 : une démo, une prise alternative, un snippet n'héritent que
        de l'écriture ; une référence de rien — jusque-là ils retombaient sur
        « edition » (paroles ET production). Rend (crédits retirés, paroles
        retirées). `garder_paroles` : une reprise (2026-11-10) garde les paroles
        et l'écriture, seule la production part. `garder_credits` : un EXTRAIT
        (2026-12-24) ne perd que les paroles entières de l'original."""
        from src.models.track import _WRITER_ROLES

        gardes = sorted(r.value for r in _WRITER_ROLES) if garder_ecriture else []
        marqueurs = ", ".join(f":r{i}" for i in range(len(gardes)))
        filtre = f"AND role NOT IN ({marqueurs})" if gardes else ""
        params = {f"r{i}": r for i, r in enumerate(gardes)}
        bilan = [0, False]
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                def retirer(tid: int) -> None:
                    if not garder_credits:
                        bilan[0] += conn.execute(
                            text(
                                "DELETE FROM credits WHERE track_id = :id "
                                f"AND source = 'heritage' {filtre}"
                            ),
                            {"id": tid, **params},
                        ).rowcount
                    if garder_paroles:
                        return
                    bilan[1] |= (
                        conn.execute(
                            text(
                                "UPDATE tracks SET lyrics = NULL, has_lyrics = 0, "
                                "lyrics_source = NULL, lyrics_scraped_at = NULL, "
                                "updated_at = :now WHERE id = :id AND lyrics_source LIKE 'heritage%'"
                            ),
                            {"id": tid, "now": datetime.now()},
                        ).rowcount
                        > 0
                    )

                retirer(track_id)
                effacer_chez_les_soeurs(conn, track_id, retirer)
            return bilan[0], bilan[1]
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_heritage({track_id}): {e}")
            return 0, False

    def retirer_duree_manuelle(self, track_id: int) -> bool:
        """Retire la seule durée `manual` (sœurs comprises) : le verdict revient
        aux autres sources (rétablir une `coupe_catalogue`, 2026-11-04)."""
        try:
            with self._ecrire() as conn:
                self._delete_observations(conn, track_id, "duration", ("manual",))
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_duree_manuelle (track_id={track_id}): {e}")
            return False

    def clear_track_duration(self, track_id: int) -> bool:
        """Efface la durée d'un morceau, **colonne ET observations**.

        Geste SÉPARÉ de `clear_track_spotify_id`, et c'est délibéré : effacer une
        durée est une décision humaine, pas une conséquence prouvée.

        ⚠️ Les OBSERVATIONS partent avec la colonne, et c'est indispensable
        depuis que la durée est un champ ARBITRÉ (lot B) : la colonne n'en est
        que la matérialisation. Vider la seule colonne laissait l'observation
        `legacy` en place, et la réconciliation la restaurait à la relecture
        suivante — constaté le 2026-09-09 sur « Yacht Music », effacée puis
        relue à 248 s. C'est la troisième forme du même défaut dans ce chantier :
        rendre un champ arbitrable oblige à faire passer TOUTES ses voies
        d'écriture ET d'effacement par les observations.
        """
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                self._delete_observations(conn, track_id, "duration")

                def vider(tid: int) -> None:
                    conn.execute(
                        text(
                            "UPDATE tracks SET duration = NULL, updated_at = :now WHERE id = :tid"
                        ),
                        {"tid": tid, "now": datetime.now()},
                    )

                vider(track_id)
                effacer_chez_les_soeurs(conn, track_id, vider)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur clear_track_duration (track_id={track_id}): {e}")
            return False
