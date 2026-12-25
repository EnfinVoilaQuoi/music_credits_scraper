"""Streams Spotify et YouTube Music : relevés, historique, arbitrage, totaux."""

import json
from datetime import datetime, timedelta

from sqlalchemy import bindparam, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from src.config import settings
from src.enrichment.observation import Observation
from src.persistence.binding import date_bind
from src.persistence.schema import tracks
from src.utils.corrections_fiches import refus_de_la_fiche
from src.utils.dates import parse_flexible
from src.utils.depot.commun import (
    CHAMP_COMPTEURS_YTM,
    COMPTEUR_SANS_VIDEO,
    lire_compteurs_ytm,
    total_ytm,
)
from src.utils.logger import get_logger
from src.utils.track_soeurs import effacer_chez_les_soeurs
from src.utils.vues_comptees import SQL_PORTEUSES, videos_d_un_autre_morceau

logger = get_logger(__name__)


class DepotStreams:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    def get_stream_observation_dates(self, source: str) -> dict[int, str | None]:
        """`{track_id: seen_at brut}` des observations de streams d'une source.

        Sert la FRAÎCHEUR du crawl : on ne redépense pas une page pour un morceau
        vu récemment, **peu importe quel run l'a vu** — une valeur récoltée
        pendant le run d'un autre artiste compte comme fraîche. D'où, là encore,
        un périmètre global.

        `seen_at` est rendu BRUT (string) comme partout sur ce chemin `text()` :
        le type TIMESTAMP le parserait en datetime et divergerait du legacy
        (piège E2).
        """
        try:
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT track_id, seen_at FROM observations "
                            "WHERE field = 'spotify_streams' AND source = :src"
                        ),
                        {"src": source},
                    )
                    .mappings()
                    .all()
                )
            return {r["track_id"]: r["seen_at"] for r in rows}
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_stream_observation_dates({source}): {e}")
            return {}

    def get_stream_observation_values(self, source: str) -> dict[int, int]:
        """`{track_id: streams}` observés par une source (valeur de l'observation,
        pas de la colonne arbitrée). `spotify_web` n'attribue que PAR ID : sa
        valeur est donc celle de l'ID propre de la fiche."""
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT track_id, value FROM observations "
                        "WHERE field = 'spotify_streams' AND source = :src"
                    ),
                    {"src": source},
                ).all()
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_stream_observation_values({source}): {e}")
            return {}
        valeurs = {}
        for track_id, value in rows:
            try:
                valeurs[track_id] = int(float(value))
            except (TypeError, ValueError):
                continue
        return valeurs

    def record_spotify_streams(
        self,
        track_id: int,
        streams: int,
        source: str,
        updated_at=None,
        *,
        daily_streams: int | None = None,
    ) -> bool:
        """Enregistre ce qu'UNE source a vu, puis arbitre la valeur de la colonne.

        updated_at : fraîcheur RÉELLE de la source — date « Last updated » de la
        page Kworb, instant du scrape pour Spotify web — sinon now().

        `source` nomme qui a lu la valeur. La clé d'upsert d'une observation étant
        `(track_id, field, source)`, deux sources coexistent sans s'écraser : c'est
        ce qui rend la comparaison Kworb / Spotify possible sans rien dupliquer.

        **La colonne n'est pas écrite par l'appelant : elle est ARBITRÉE ici.**
        Chaque source ne déclare que ce qu'elle a vu ; la valeur inscrite est le
        verdict de `reconcile_spotify_streams`, recalculé dans la MÊME transaction
        à partir de toutes les observations du morceau. L'ordre d'exécution des
        sources n'a donc aucun effet : « Kworb puis Spotify » et « Spotify puis
        Kworb » laissent la base dans le même état.

        `daily_streams=None` laisse `spotify_daily_streams` INTACT : Spotify web
        ne publie aucun chiffre quotidien, et y écrire None effacerait la valeur
        de Kworb, seule source à en donner.
        """
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                if source == "kworb" and self._somme_d_une_page_partielle(
                    conn, track_id, streams, updated_at
                ):
                    return True
                # seen_at = fraîcheur de la source VERBATIM (chemin text() de
                # `_upsert_observations`) : date « Last updated » pour Kworb,
                # instant du scrape pour Spotify.
                self._upsert_observations(
                    conn,
                    track_id,
                    # Champ canonique : `reconcile.SPOTIFY_STREAMS_FIELD` (importé
                    # localement dans `_arbitrer_streams`, cf. cycle d'imports).
                    [Observation("spotify_streams", streams, source, seen_at=updated_at)],
                )
                if daily_streams is not None:
                    # Avant l'arbitrage, qui lit ce rythme.
                    conn.execute(
                        update(tracks)
                        .where(tracks.c.id == track_id)
                        .values(spotify_daily_streams=daily_streams)
                    )
                values = self._arbitrer_streams(conn, track_id)
                if daily_streams is not None:
                    values["spotify_daily_streams"] = daily_streams
                if values:
                    conn.execute(update(tracks).where(tracks.c.id == track_id).values(**values))
                # Historique : l'ID PRINCIPAL de la fiche (une source à valeur
                # unique ne s'alimente que depuis lui), jamais bloquant.
                principal = conn.execute(
                    select(tracks.c.spotify_id).where(tracks.c.id == track_id)
                ).scalar()
                self._noter_lecture_compteur(
                    conn, principal, source, streams, daily_streams, updated_at
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_spotify_streams (track_id={track_id}): {e}")
            return False

    #: Une somme Kworb plus basse ne remplace pas celle d'une autre page d'artiste lue
    #: depuis moins de tant de jours, si elle n'est inférieure que de cette part.
    PAGE_PARTIELLE_JOURS = 14
    PAGE_PARTIELLE_RAPPORT = 1.25

    def _somme_d_une_page_partielle(self, conn, track_id: int, streams, lu_le) -> bool:
        """La page Kworb de l'invité ne liste parfois qu'un des deux envois du morceau
        (« In the Morning » : 267 M chez Drake, 279 M chez J. Cole) : la somme de la
        fiche, commune aux lignes sœurs, dépendait de l'artiste passé en dernier (revue
        du 2026-12-25, P2). Un compteur ne baisse pas : la plus haute reste. Bornée en
        temps et en écart, pour qu'une attribution corrigée finisse par passer."""
        connue = conn.execute(
            text(
                "SELECT o.value, o.seen_at FROM observations o JOIN tracks t ON t.id = o.track_id "
                "WHERE o.track_id = :t AND o.field = 'spotify_streams' AND o.source = 'kworb' "
                "AND EXISTS (SELECT 1 FROM tracks s WHERE s.genius_id = t.genius_id "
                "AND s.artist_id <> t.artist_id)"
            ),
            {"t": track_id},
        ).first()
        vue = parse_flexible(connue.seen_at) if connue else None
        if vue is None or not streams:
            return False
        avant = int(connue.value)
        if not streams < avant <= streams * self.PAGE_PARTIELLE_RAPPORT:
            return False
        jours = ((parse_flexible(lu_le) or datetime.now()) - vue).days
        return jours <= self.PAGE_PARTIELLE_JOURS

    #: Au-delà, une lecture d'historique est purgée (au passage d'une nouvelle). Trois
    #: ans (décision utilisateur 2026-12-24, 180 jours avant) : une lecture perdue ne se
    #: rattrape pas, et les courbes d'évolution des streams en auront besoin.
    LECTURES_COMPTEURS_JOURS = 3 * 365

    def noter_lecture_edition(self, spotify_id: str, valeur: int, source: str, lu_le=None) -> bool:
        """Le compteur lu sur l'ID d'une ÉDITION : à l'historique seulement, sous cet
        ID — il ne dit pas le compteur de la fiche (`update_spotify_streams._record`)."""
        try:
            with self.engine.begin() as conn:
                self._noter_lecture_compteur(conn, spotify_id, source, valeur, None, lu_le)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur noter_lecture_edition ({spotify_id}): {e}")
            return False

    @staticmethod
    def _noter_lecture_compteur(
        conn, spotify_id, source: str, valeur, quotidien, lu_le=None
    ) -> None:
        """Historique des compteurs (e61) — écrivain dédié, ADDITIF, jamais bloquant.

        Une lecture par (ID Spotify, source, jour) : la plus récente du jour
        l'emporte. Écrit dans la transaction de l'appelant (`conn`) ; un échec est
        journalisé et n'empêche jamais l'écriture du compteur qu'il accompagne.
        Les lectures de cet ID de plus de `LECTURES_COMPTEURS_JOURS` jours sont
        purgées au passage. Aucune colonne de fiche n'en dépend : rien à
        recalculer.
        """
        if not spotify_id or valeur is None:
            return
        try:
            if isinstance(lu_le, str):
                lu_le = datetime.fromisoformat(lu_le)
            lu_le = (lu_le or datetime.now()).replace(tzinfo=None)
            conn.execute(
                text(
                    "INSERT INTO lectures_compteurs "
                    "(spotify_id, source, valeur, quotidien, lu_le, jour) "
                    "VALUES (:sid, :source, :valeur, :quotidien, :lu_le, :jour) "
                    "ON CONFLICT(spotify_id, source, jour) DO UPDATE SET "
                    "valeur = excluded.valeur, quotidien = excluded.quotidien, "
                    "lu_le = excluded.lu_le WHERE excluded.lu_le >= lu_le"
                ),
                {
                    "sid": spotify_id,
                    "source": source,
                    "valeur": int(valeur),
                    "quotidien": None if quotidien is None else int(quotidien),
                    "lu_le": lu_le.strftime("%Y-%m-%d %H:%M:%S"),
                    "jour": lu_le.strftime("%Y-%m-%d"),
                },
            )
            limite = datetime.now() - timedelta(days=DepotStreams.LECTURES_COMPTEURS_JOURS)
            conn.execute(
                text("DELETE FROM lectures_compteurs WHERE spotify_id = :sid AND lu_le < :limite"),
                {"sid": spotify_id, "limite": limite.strftime("%Y-%m-%d %H:%M:%S")},
            )
        except (SQLAlchemyError, ValueError, TypeError) as e:
            logger.warning(f"Historique des compteurs non écrit ({spotify_id}, {source}): {e}")

    def historique_compteurs(self, spotify_ids) -> list[tuple[int, datetime]]:
        """Lectures passées d'un ou plusieurs ID Spotify : `[(valeur, lu_le)]`, triées.

        Même format que `compteurs_partages.lectures`. Toutes sources confondues
        (Kworb et Spotify web), les ID réunis (deux fiches qui se partagent un
        compteur se lisent d'un seul tenant en passant les deux).
        """
        ids = [spotify_ids] if isinstance(spotify_ids, str) else [i for i in spotify_ids if i]
        if not ids:
            return []
        requete = text(
            "SELECT valeur, lu_le FROM lectures_compteurs "
            "WHERE spotify_id IN :ids ORDER BY lu_le, id"
        ).bindparams(bindparam("ids", expanding=True))
        with self.engine.connect() as conn:
            lignes = conn.execute(requete, {"ids": ids}).all()
        return [
            (int(v), lu if isinstance(lu, datetime) else datetime.fromisoformat(str(lu)))
            for v, lu in lignes
        ]

    def lectures_web_par_id(self, spotify_ids) -> dict[str, list[tuple[int, datetime]]]:
        """`{ID Spotify: [(compteur, lu le)]}` : les lectures du seul lecteur web
        (`spotify_web`), ID par ID — Kworb compte à un autre rythme, son nombre ne
        se compare pas à l'unité (`compteurs_partages.paires_au_compteur_exact`)."""
        ids = sorted({i for i in spotify_ids if i})
        if not ids:
            return {}
        requete = text(
            "SELECT spotify_id, valeur, lu_le FROM lectures_compteurs "
            "WHERE source = 'spotify_web' AND spotify_id IN :ids ORDER BY lu_le, id"
        ).bindparams(bindparam("ids", expanding=True))
        par_id: dict[str, list[tuple[int, datetime]]] = {}
        with self.engine.connect() as conn:
            for sid, v, lu in conn.execute(requete, {"ids": ids}):
                lu = lu if isinstance(lu, datetime) else datetime.fromisoformat(str(lu))
                par_id.setdefault(sid, []).append((int(v), lu))
        return par_id

    def forget_spotify_streams_observation(self, track_id: int, source: str) -> bool:
        """Retire l'observation de streams d'UNE source, puis ré-arbitre la colonne.

        Pendant de `record_spotify_streams`, pour une observation que sa source ne
        confirme plus (2026-09-23) : l'arbitrage est une priorité PURE, sans
        fraîcheur, donc une valeur Kworb qu'aucun run ne réécrit plus garde la
        colonne indéfiniment — Kanye « Runaway » affichait 35 M (une ligne Kworb
        d'avant la règle des IDs partagés) contre 1,26 Md lus sur Spotify.

        S'il ne reste AUCUNE observation, la colonne est VIDÉE (comme
        `clear_track_spotify_id`) : laisser le chiffre en place en ferait une
        valeur sans source. Le quotidien ne vient que de Kworb et n'est pas
        arbitré : il part avec l'observation Kworb.
        """
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)

                # Lignes sœurs comprises : laissée chez l'une, l'observation
                # reviendrait par l'union de fin de transaction.
                def oublier(tid: int) -> int:
                    supprimees = conn.execute(
                        text(
                            "DELETE FROM observations WHERE track_id = :tid "
                            "AND field = 'spotify_streams' AND source = :src"
                        ),
                        {"tid": tid, "src": source},
                    ).rowcount
                    if supprimees:
                        valeurs = self._arbitrer_streams(conn, tid) or {
                            "spotify_streams": None,
                            "spotify_streams_updated": None,
                        }
                        if source == "kworb":
                            valeurs["spotify_daily_streams"] = None
                        conn.execute(update(tracks).where(tracks.c.id == tid).values(**valeurs))
                    return supprimees

                if not oublier(track_id):
                    return False
                effacer_chez_les_soeurs(conn, track_id, oublier)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur forget_spotify_streams_observation({track_id}, {source}): {e}")
            return False

    def _arbitrer_streams(self, conn, track_id: int) -> dict:
        """Colonnes de streams à écrire, d'après TOUTES les observations du morceau.

        Le `seen_at` retenu est celui de l'observation GAGNANTE, pas l'instant du
        présent appel : sans quoi une écriture Spotify daterait d'aujourd'hui une
        valeur qui vient en réalité de la dernière mise à jour de Kworb.
        """
        # Import LOCAL : `src.enrichment.reconcile` tire `src.utils.*`, dont
        # l'`__init__` importe `DataEnricher` — un import au sommet reboucle sur
        # ce module. C'est l'idiome anti-cycle déjà en place chez les providers.
        from src.enrichment.reconcile import SPOTIFY_STREAMS_FIELD, reconcile_spotify_streams

        if self._compteur_partage(conn, track_id):
            # Règle 2a (2026-10-27) : Spotify partage ce compteur avec une autre
            # fiche, qui le porte ; ici il ne compte pas. Les observations restent.
            return {
                "spotify_streams": None,
                "spotify_streams_updated": None,
                "spotify_daily_streams": None,
            }
        observations = [
            o for o in self._get_observations(conn, track_id) if o.field == SPOTIFY_STREAMS_FIELD
        ]
        rythme = conn.execute(
            select(tracks.c.spotify_daily_streams).where(tracks.c.id == track_id)
        ).scalar()
        verdict = reconcile_spotify_streams(observations, settings.streams_master, rythme)
        if verdict is None and observations:
            # Que des « 0 » : aucune mesure, la colonne se vide.
            return {
                "spotify_streams": None,
                "spotify_streams_updated": None,
                "spotify_daily_streams": None,
            }
        if verdict is None:
            return {}
        value = self._as_int_or_none(verdict.value)
        if value is None:
            logger.warning(
                f"Streams non numériques pour track_id={track_id} "
                f"(source {verdict.source}, valeur {verdict.value!r}) — colonne inchangée"
            )
            return {}
        gagnante = next((o for o in observations if o.source == verdict.source), None)
        vue_le = gagnante.seen_at if gagnante is not None else None
        return {
            "spotify_streams": value,
            "spotify_streams_updated": date_bind(vue_le or datetime.now()),
        }

    def record_ytm_compteurs(self, track_id: int, compteurs: dict[str, int]) -> bool:
        """Enregistre les compteurs YouTube Music qu'un run a COMPTÉS sans mesure
        exacte derrière — piste d'album sans videoId (clé `COMPTEUR_SANS_VIDEO…`)
        ou vidéo dont l'API n'a pas rendu de `viewCount` (clé = videoId, compteur
        arrondi d'ytmusicapi). Ce sont des FAITS, lus tels quels : le total
        `ytm_streams` n'est calculé que par `_rematerialiser_fiche`, qui les
        ajoute aux vues des vidéos mesurées (2026-10-20 : le run écrivait son
        total, que le recalcul suivant remplaçait — le dernier écrivain gagnait).

        La lecture la plus récente REMPLACE la précédente (le run relit toute la
        fiche) ; vide, elle retire le fait."""
        try:
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                if compteurs:
                    self._upsert_observations(
                        conn,
                        track_id,
                        [
                            Observation(
                                self.CHAMP_COMPTEURS_YTM,
                                json.dumps(dict(sorted(compteurs.items()))),
                                "ytmusic",
                                seen_at=datetime.now(),
                            )
                        ],
                    )
                else:
                    conn.execute(
                        text("DELETE FROM observations WHERE track_id = :t AND field = :f"),
                        {"t": track_id, "f": self.CHAMP_COMPTEURS_YTM},
                    )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_ytm_compteurs (track_id={track_id}): {e}")
            return False

    CHAMP_COMPTEURS_YTM = CHAMP_COMPTEURS_YTM

    COMPTEUR_SANS_VIDEO = COMPTEUR_SANS_VIDEO

    @classmethod
    def _compteurs_ytm(cls, conn, track_id: int) -> dict[str, int]:
        valeur = conn.execute(
            text("SELECT value FROM observations WHERE track_id = :t AND field = :f"),
            {"t": track_id, "f": cls.CHAMP_COMPTEURS_YTM},
        ).scalar()
        return lire_compteurs_ytm(valeur, track_id)

    def recalculer_vues_ytm(self, track_id: int) -> int | None:
        """Recalcule `ytm_streams` depuis les vidéos de la fiche déjà mesurées et
        ses compteurs sans mesure exacte (`record_ytm_compteurs`), hors les
        vidéos qui ne sont pas le morceau (`utils.vues_comptees`, relues en
        base, verdicts « ✓ Normal » compris) et hors celles qu'une autre fiche du
        même artiste porte (règle du run YTM). Sans rien de comptable, le total
        est VIDÉ — une valeur ancienne y compterait encore la vidéo écartée. Rend
        le nouveau total (ou None).

        Les exclusions ne viennent plus de l'appelant (2026-11-22, chantier A) :
        un ensemble passé à la main donnait un total que le verdict de la
        colonne (`_rematerialiser_fiche`, exclusions relues en base) défaisait
        au prochain recalcul. Par `_ecrire` : la fiche et ses sœurs suivent."""
        try:
            with self._ecrire() as conn:
                self._toucher(conn, track_id)
                return self._recalculer_vues_ytm(conn, track_id)
        except SQLAlchemyError as e:
            logger.error(f"Erreur recalculer_vues_ytm (track_id={track_id}): {e}")
            return None

    def _recalculer_vues_ytm(self, conn, track_id: int) -> int | None:
        """Corps de `recalculer_vues_ytm`, dans la transaction de l'appelant."""
        aid = conn.execute(
            text("SELECT artist_id FROM tracks WHERE id = :t"), {"t": track_id}
        ).scalar()
        # Les vidéos PROPRES à la fiche (aucun autre morceau ne les porte), mesurées
        # ou non.
        porteuses = conn.execute(
            text(SQL_PORTEUSES.format(filtre="AND v.track_id = :t")), {"t": track_id}
        ).mappings()
        partagees = videos_d_un_autre_morceau(porteuses)
        propres = {
            vid: vues
            for vid, vues in conn.execute(
                text("SELECT video_id, views FROM track_videos WHERE track_id = :t"),
                {"t": track_id},
            )
            if vid not in partagees
        }
        exclues = self._videos_exclues(conn, track_id, aid)
        total = total_ytm(propres, self._compteurs_ytm(conn, track_id), exclues)
        if total is not None:
            # La date du RELEVÉ, pas celle du calcul : un recalcul ne relit rien.
            # À l'heure du calcul, un simple alignement des sœurs datait du jour
            # 11 240 fiches relevées des jours plus tôt (2026-12-21).
            releve = self._date_du_releve_ytm(conn, track_id, propres, exclues) or datetime.now()
            conn.execute(
                update(tracks)
                .where(tracks.c.id == track_id)
                .values(ytm_streams=total, ytm_streams_updated=releve)
            )
            self._upsert_observations(
                conn,
                track_id,
                [Observation("ytm_streams", total, "ytmusic", seen_at=releve)],
            )
            return total
        # Sans total, pas de date de relevé (686 fiches la gardaient, 2026-12-23).
        conn.execute(
            update(tracks)
            .where(tracks.c.id == track_id)
            .values(ytm_streams=None, ytm_streams_updated=None)
        )
        conn.execute(
            text("DELETE FROM observations WHERE track_id = :t AND field = 'ytm_streams'"),
            {"t": track_id},
        )
        return None

    def _date_du_releve_ytm(self, conn, track_id: int, propres, exclues) -> datetime | None:
        """La lecture la plus récente parmi les faits du total : vues des vidéos
        comptées et compteurs du run (`record_ytm_compteurs`). None : aucune
        n'est datée."""
        dates = [
            quand
            for vid, quand in conn.execute(
                text("SELECT video_id, views_updated FROM track_videos WHERE track_id = :t"),
                {"t": track_id},
            )
            if propres.get(vid) is not None and vid not in exclues
        ]
        dates.append(
            conn.execute(
                text("SELECT seen_at FROM observations WHERE track_id = :t AND field = :f"),
                {"t": track_id, "f": self.CHAMP_COMPTEURS_YTM},
            ).scalar()
        )
        return max((datetime.fromisoformat(str(d)) for d in dates if d), default=None)

    def update_track_video_views(
        self, track_id: int, views: int | None, kind: str | None = None
    ) -> bool:
        """Met à jour les vues de LA vidéo YouTube d'un morceau + sa catégorie.

        SÉPARÉ de `update_track_ytm_streams` (qui somme audio+clip) : c'est la
        réponse au « différencier un clip d'un morceau classique ». Écriture en
        `text()` non typé + `CURRENT_TIMESTAMP` (pas de bind date typé →
        contourne le piège TIMESTAMP double-face). `kind` en COALESCE : un appel
        sans catégorie ne l'efface pas ; « unknown » (le classement n'a rien
        reconnu) ne remplace pas une nature connue — ce n'est pas un constat.
        Les sœurs suivent en fin de transaction (`aligner_lien_youtube_des_soeurs`).

        Ces colonnes décrivent la vidéo du LIEN `youtube_url` : sans lien, rien
        n'est écrit. Une nature posée sur une ligne sans lien échappait à
        l'alignement des sœurs, qui ne regarde que les lignes à lien (propriété
        hypothesis, 2026-10-30 : « audio » chez Swing, « clip » chez Isha).
        """
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                conn.execute(
                    text(
                        "UPDATE tracks SET youtube_video_views = :views, "
                        "youtube_video_kind = CASE WHEN :kind IS NULL OR (:kind = 'unknown' "
                        "AND COALESCE(youtube_video_kind, '') NOT IN ('', 'unknown')) "
                        "THEN youtube_video_kind ELSE :kind END, "
                        "youtube_video_views_updated = CURRENT_TIMESTAMP, "
                        "updated_at = :now WHERE id = :tid "
                        "AND youtube_url IS NOT NULL AND youtube_url != ''"
                    ),
                    {"views": views, "kind": kind, "now": datetime.now(), "tid": track_id},
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur update_track_video_views (track_id={track_id}): {e}")
            return False

    # ──────────────────────────────────────────────────────────────────────────
    # Vidéos YouTube d'un morceau (table `track_videos`, e20)
    # ──────────────────────────────────────────────────────────────────────────

    def recalculer_streams(self, track_id: int) -> bool:
        """Recalcule la fiche et ses sœurs (`_ecrire` + `_toucher`) après un
        refus de compteur posé ou levé (règle 2a) : rien d'autre ne bouge, seul
        le verdict des streams change."""
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur recalculer_streams({track_id}): {e}")
            return False

    def _compteur_partage(self, conn, track_id: int) -> bool:
        """L'ID Spotify PRINCIPAL de la fiche a son compteur refusé ici
        (`corrections_fiches.compteurs_refuses`) : il compte sur une autre fiche."""
        principal = conn.execute(
            text("SELECT spotify_id FROM tracks WHERE id = :id"), {"id": track_id}
        ).scalar()
        if not principal:
            return False
        # Dans CETTE transaction : une seconde connexion ne voyait ni le refus
        # qu'elle vient d'écrire, ni la bonne base sur une copie (A12).
        return principal in refus_de_la_fiche(conn, track_id, "compteur_spotify")

    def record_variant_streams(
        self,
        track_id: int,
        spotify_id: str,
        streams: int,
        daily_streams: int | None,
        seen_at,
        label: str | None = None,
        variant_track_id: int | None = None,
    ) -> bool:
        """Compteur d'une RENDITION du morceau (e28) — écrivain dédié.

        `variant_track_id` (e29) : la version a sa propre fiche — l'indication
        reste sur le souche, les streams vivent sur la fiche.

        Une rendition (« DKR - Bonus Track ») se rattache au morceau souche avec
        son compteur PROPRE : ni observation, ni arbitrage, ni colonne
        `spotify_streams` — elle s'affiche après le total et n'y entre jamais.
        Source unique (Kworb) à ce jour ; la valeur est remplacée à chaque passe.

        Une ligne déjà connue comme ÉDITION n'est pas requalifiée ici (rien
        n'est écrit, `False`) : la nature d'un ID ne change pas au détour d'un
        compteur.
        """
        if not spotify_id:
            return False
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                nature = conn.execute(
                    text(
                        "SELECT kind FROM track_spotify_ids "
                        "WHERE track_id = :tid AND spotify_id = :sid"
                    ),
                    {"tid": track_id, "sid": spotify_id},
                ).scalar()
                if nature is not None and nature != "rendition":
                    logger.warning(
                        f"record_variant_streams : {spotify_id} est une {nature} du "
                        f"morceau #{track_id}, compteur de rendition ignoré"
                    )
                    return False
                params = {
                    "tid": track_id,
                    "sid": spotify_id,
                    "streams": int(streams),
                    "daily": daily_streams,
                    "at": seen_at,
                    "label": label,
                    "fiche": variant_track_id,
                }
                if nature is None:
                    conn.execute(
                        text(
                            "INSERT INTO track_spotify_ids "
                            "(track_id, spotify_id, source, is_primary, seen_at, kind, label, "
                            "streams, daily_streams, streams_at, variant_track_id) "
                            "VALUES (:tid, :sid, 'kworb', 0, :at, 'rendition', :label, "
                            ":streams, :daily, :at, :fiche)"
                        ),
                        params,
                    )
                else:
                    conn.execute(
                        text(
                            "UPDATE track_spotify_ids SET streams = :streams, "
                            "daily_streams = :daily, streams_at = :at, "
                            "label = COALESCE(:label, label), seen_at = :at, "
                            "variant_track_id = COALESCE(:fiche, variant_track_id) "
                            "WHERE track_id = :tid AND spotify_id = :sid"
                        ),
                        params,
                    )
                # Une rendition est lue par SON ID : c'est une lecture d'historique.
                self._noter_lecture_compteur(
                    conn, spotify_id, "kworb", streams, daily_streams, seen_at
                )
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_variant_streams (track_id={track_id}): {e}")
            return False
