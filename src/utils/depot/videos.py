"""Vidéos d'une fiche (`track_videos`) et son lien YouTube."""

from datetime import datetime

from sqlalchemy import func, literal, or_, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from src.models import TrackVideo
from src.persistence.schema import tracks
from src.utils.corrections_fiches import videos_refusees
from src.utils.depot.commun import _duree_video, _recherche_en_json, source_lien_retenue
from src.utils.logger import get_logger
from src.utils.track_mapper import chaine_de_ligne, duree_video_de_ligne, recherche_de_ligne
from src.utils.track_soeurs import aligner_lien_youtube_des_soeurs, effacer_chez_les_soeurs
from src.utils.youtube_utils import extract_video_id

logger = get_logger(__name__)


class DepotVideos:
    """Classe mixte de `TrackRepository`. Requiert `self.engine`."""

    @staticmethod
    def _videos_exclues(conn, track_id: int, artist_id) -> set[str]:
        """Les vidéos de la fiche dont les vues ne comptent pas
        (`utils.vues_comptees`, décision utilisateur 2026-10-10), lues dans la
        transaction en cours — verdicts « ✓ Normal » compris."""
        from types import SimpleNamespace

        from src.persistence.schema import revue_verdicts
        from src.utils.vues_comptees import DETECTEUR, SQL_GROUPES, videos_exclues

        ligne = (
            conn.execute(
                text(
                    "SELECT t.id, t.title, t.genius_id, t.album, t.primary_artist_name, "
                    "a.name AS artiste FROM tracks t "
                    "LEFT JOIN artists a ON a.id = t.artist_id WHERE t.id = :t"
                ),
                {"t": track_id},
            )
            .mappings()
            .first()
        )
        if ligne is None:
            return set()
        fiche = SimpleNamespace(
            id=ligne["id"],
            title=ligne["title"],
            genius_id=ligne["genius_id"],
            album=ligne["album"],
            primary_artist_name=ligne["primary_artist_name"],
            featured_artists_list=[
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT name FROM credits "
                        "WHERE track_id = :t AND role = 'Featured Artist'"
                    ),
                    {"t": track_id},
                )
            ],
            artist=SimpleNamespace(name=ligne["artiste"]),
            groupes_artiste=tuple(
                r.related_name
                for r in conn.execute(text(f"{SQL_GROUPES} AND artist_id = :a"), {"a": artist_id})
            ),
            # Règle A (2026-11-19) : la durée d'une vidéo contre les catalogues.
            durations_observees={
                r[0]: int(float(r[1]))
                for r in conn.execute(
                    text(
                        "SELECT source, value FROM observations "
                        "WHERE track_id = :t AND field = 'duration'"
                    ),
                    {"t": track_id},
                )
                if r[1]
            },
        )
        videos = [
            SimpleNamespace(
                video_id=r["video_id"],
                title=r["title"],
                source=r["source"],
                recherche=recherche_de_ligne(r["recherche"]),
                duration=r["duration"],
            )
            for r in conn.execute(
                text(
                    "SELECT video_id, title, source, recherche, duration FROM track_videos "
                    "WHERE track_id = :t"
                ),
                {"t": track_id},
            ).mappings()
        ]
        # Même portée que `verdicts_revue` : sur une page Genius, le verdict posé
        # chez une ligne SŒUR vaut pour l'enregistrement (5 totaux YTM faux,
        # 2026-12-22).
        portee = revue_verdicts.c.artist_id == artist_id
        if ligne["genius_id"]:
            portee |= revue_verdicts.c.cle.startswith(f"g{ligne['genius_id']}|", autoescape=True)
        valides = {
            r[0]
            for r in conn.execute(
                # « Normal » seulement, comme `cles_validees` et l'audit : un
                # « indécidable » ne dit pas que la vidéo est la sienne (J1).
                select(revue_verdicts.c.cle).where(
                    portee,
                    revue_verdicts.c.detecteur == DETECTEUR,
                    revue_verdicts.c.verdict == "normal",
                )
            )
        }
        return videos_exclues(fiche, videos, valides)

    def update_track_youtube_url(self, track_id: int, url: str, source: str) -> bool:
        """Persiste le lien YouTube d'un morceau + sa provenance.

        Priorité des sources : 'manual' (choix utilisateur) ≥ 'genius_media' >
        'search_auto'. Un lien 'manual' ou 'genius_media' écrase n'importe quoi ;
        un 'search_auto' ne remplace JAMAIS un 'genius_media' ni un 'manual'.
        """
        protected = ("manual", "genius_media")
        if extract_video_id(url) in self._videos_refusees(track_id):
            logger.info(f"🚫 Lien YouTube {url} refusé pour le morceau #{track_id} — ignoré")
            return False
        try:
            stmt = (
                update(tracks)
                .where(
                    tracks.c.id == track_id,
                    or_(
                        literal(source).in_(protected),
                        tracks.c.youtube_url.is_(None),
                        tracks.c.youtube_url == "",
                        func.coalesce(tracks.c.youtube_url_source, "").notin_(protected),
                    ),
                )
                .values(youtube_url=url, youtube_url_source=source, updated_at=datetime.now())
            )
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                conn.execute(stmt)
                # Un ✔️ vaut pour l'ENREGISTREMENT : la sœur qui a déjà un lien
                # ne le recevrait jamais par le comblement (2026-10-26).
                aligner_lien_youtube_des_soeurs(conn, track_id, page_relue=source == "genius_media")
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur update_track_youtube_url (track_id={track_id}): {e}")
            return False

    def clear_track_youtube_link(self, track_id: int) -> bool:
        """Efface le lien YouTube et sa provenance (repasse en recherche live),
        chez les lignes sœurs aussi quand elles portent la MÊME vidéo : laissé
        chez l'une, `_aligner_lien_youtube` le rendait à la synchronisation
        suivante (« Ghost Town », « Sky High », retirés par la règle
        `video_partagee` le 2026-10-29 chez une seule ligne)."""
        try:
            with self._ecrire() as conn:  # chantier A : recalcul en fin de transaction
                self._toucher(conn, track_id)
                lien = conn.execute(
                    text("SELECT youtube_url FROM tracks WHERE id = :t"), {"t": track_id}
                ).scalar()
                video = extract_video_id(lien) if lien else None

                def vider(tid: int) -> None:
                    if tid != track_id:
                        sien = conn.execute(
                            text("SELECT youtube_url FROM tracks WHERE id = :t"), {"t": tid}
                        ).scalar()
                        if not video or not sien or extract_video_id(sien) != video:
                            return
                    conn.execute(
                        update(tracks).where(tracks.c.id == tid)
                        # La nature et les vues décrivaient la vidéo du lien :
                        # elles partent avec lui (sans lien, l'alignement des
                        # sœurs ne les voit plus).
                        .values(
                            youtube_url=None,
                            youtube_url_source=None,
                            youtube_video_kind=None,
                            youtube_video_views=None,
                            youtube_video_views_updated=None,
                            updated_at=datetime.now(),
                        )
                    )

                vider(track_id)
                effacer_chez_les_soeurs(conn, track_id, vider)
            return True
        except SQLAlchemyError as e:
            logger.error(f"Erreur clear_track_youtube_link (track_id={track_id}): {e}")
            return False

    def _videos_refusees(self, track_id: int) -> set[str]:
        """Les vidéos que l'utilisateur a rejetées pour cette fiche (`fiches.json`)."""
        from types import SimpleNamespace

        try:
            with self.engine.connect() as conn:
                r = conn.execute(
                    text(
                        "SELECT t.title, t.album, t.genius_id, a.name FROM tracks t "
                        "LEFT JOIN artists a ON a.id = t.artist_id WHERE t.id = :id"
                    ),
                    {"id": track_id},
                ).first()
        except SQLAlchemyError as e:
            # Base indisponible : l'écriture qui suit échouera et rendra son
            # propre repli — ce filtre ne doit pas lever à sa place.
            logger.warning(f"Refus de vidéos illisibles (track_id={track_id}): {e}")
            return set()
        if r is None or not r[3]:
            return set()
        fiche = SimpleNamespace(
            title=r[0], album=r[1], genius_id=r[2], artist=SimpleNamespace(name=r[3])
        )
        return videos_refusees(fiche)

    def record_track_videos(self, track_id: int, videos) -> int:
        """Enregistre ce qu'UNE passe a vu des vidéos d'un morceau. Écrivain DÉDIÉ.

        `save_track` n'écrit JAMAIS cette table — même raison que pour
        `certifications` et `relationships` (2026-09-06) : une façade appelée par
        treize flux dont douze ignorent la donnée ne peut pas l'écrire sans
        rendre tout retrait impossible.

        **Additif par construction**, à la manière des observations : aucun
        producteur ne connaît la liste COMPLÈTE des vidéos d'un morceau — le
        catalogue Genius en donne une, le canal YTM une autre, la recherche une
        troisième. Une écriture « autoritative » qui remplacerait tout ferait
        perdre à chaque passe ce que les autres ont trouvé. Le retrait est donc
        un geste EXPLICITE (`forget_track_video`), jamais un effet de bord.

        Un champ à None laisse la valeur en place : la passe des vues ne connaît
        pas la provenance du lien, celle des streams ne connaît pas les vues.
        `views_updated` n'est daté que quand des vues sont réellement écrites —
        sinon une passe de streams daterait d'aujourd'hui des vues qu'elle n'a
        pas relevées. La provenance suit `source_lien_retenue`, la même règle que
        la colonne `tracks.youtube_url`.

        Returns:
            Nombre de vidéos écrites (insérées ou mises à jour).
        """
        videos = [v for v in (videos or []) if v and v.video_id]
        if videos:
            # Une vidéo rejetée À LA MAIN ne revient par aucun producteur.
            refusees = self._videos_refusees(track_id)
            videos = [v for v in videos if v.video_id not in refusees]
        if not videos:
            return 0
        now = datetime.now()
        ecrites = 0
        try:
            # Chantier A : le total `ytm_streams` (et celui des sœurs) suit les
            # vues écrites, en fin de transaction — sans quoi la colonne gardait
            # la somme du relevé précédent (invariant `colonne_verdict`).
            with self._ecrire() as conn:
                # La fiche, et les autres fiches de l'artiste qui portent ces
                # vidéos : une vidéo partagée n'est comptée par AUCUNE.
                self._toucher(
                    conn,
                    track_id,
                    *self._porteurs_des_videos(conn, track_id, [v.video_id for v in videos]),
                )
                existantes = {
                    r["video_id"]: r
                    for r in conn.execute(
                        text(
                            "SELECT video_id, url, kind, source, views, title, duration, "
                            "channel, channel_id FROM track_videos WHERE track_id = :tid"
                        ),
                        {"tid": track_id},
                    )
                    .mappings()
                    .all()
                }
                for video in videos:
                    ancienne = existantes.get(video.video_id)
                    if ancienne is None:
                        conn.execute(
                            text(
                                "INSERT INTO track_videos (track_id, video_id, url, kind, "
                                "source, views, views_updated, created_at, title, recherche, "
                                "duration, channel, channel_id) "
                                "VALUES (:tid, :vid, :url, :kind, :source, :views, :vu, :now, "
                                ":title, :recherche, :duration, :channel, :channel_id)"
                            ),
                            {
                                "tid": track_id,
                                "vid": video.video_id,
                                "url": video.url,
                                "kind": video.kind,
                                "source": video.source,
                                "views": video.views,
                                "vu": now if video.views is not None else None,
                                "now": now,
                                "title": video.title,
                                "recherche": _recherche_en_json(video.recherche),
                                "duration": _duree_video(video.duration),
                                "channel": video.channel or None,
                                "channel_id": video.channel_id or None,
                            },
                        )
                    else:
                        conn.execute(
                            text(
                                "UPDATE track_videos SET url = :url, kind = :kind, "
                                "source = :source, views = :views, title = :title, "
                                "views_updated = COALESCE(:vu, views_updated), "
                                "recherche = COALESCE(:recherche, recherche), "
                                "duration = :duration, "
                                "channel = COALESCE(:channel, channel), "
                                "channel_id = COALESCE(:channel_id, channel_id) "
                                "WHERE track_id = :tid AND video_id = :vid"
                            ),
                            {
                                "tid": track_id,
                                "vid": video.video_id,
                                "url": video.url or ancienne["url"],
                                "kind": video.kind or ancienne["kind"],
                                "title": video.title or ancienne["title"],
                                "source": source_lien_retenue(ancienne["source"], video.source),
                                "views": (
                                    video.views if video.views is not None else ancienne["views"]
                                ),
                                "vu": now if video.views is not None else None,
                                "recherche": _recherche_en_json(video.recherche),
                                # La vidéo est la même : une durée lue remplace
                                # l'ancienne, une absence ne vide jamais.
                                "duration": _duree_video(video.duration) or ancienne["duration"],
                                # De même pour la chaîne (e63).
                                "channel": video.channel or None,
                                "channel_id": video.channel_id or None,
                            },
                        )
                    ecrites += 1
            return ecrites
        except SQLAlchemyError as e:
            logger.error(f"Erreur record_track_videos (track_id={track_id}): {e}")
            return 0

    def poser_recherches_videos(self, faits) -> int:
        """Remplit `track_videos.recherche` (e60) des vidéos `search_auto` posées
        AVANT qu'on garde ce que la recherche avait vu. `faits` : `(track_id,
        video_id, {"titre", "artistes", "album"})`. Ne remplace jamais une
        valeur en place ; les totaux YTM concernés suivent en fin de
        transaction (le verdict des vues comptées les rejuge). Rend le nombre
        de vidéos remplies."""
        faits = [(t, v, _recherche_en_json(r)) for t, v, r in faits or []]
        faits = [(t, v, r) for t, v, r in faits if r]
        if not faits:
            return 0
        remplies = 0
        try:
            with self._ecrire() as conn:
                for track_id, video_id, recherche in faits:
                    n = conn.execute(
                        text(
                            "UPDATE track_videos SET recherche = :r WHERE track_id = :t "
                            "AND video_id = :v AND source = 'search_auto' AND recherche IS NULL"
                        ),
                        {"r": recherche, "t": track_id, "v": video_id},
                    ).rowcount
                    if n:
                        self._toucher(conn, track_id)
                        remplies += n
            return remplies
        except SQLAlchemyError as e:
            logger.error(f"Erreur poser_recherches_videos : {e}")
            return 0

    #: Sources d'une durée tirée des vidéos (`duree_youtube`).
    _SOURCES_DUREE_VIDEO = ("youtube", "youtube_video", "youtube_officiel")

    def _retirer_durees_video(self, conn, track_id: int, sauf: str | None = None) -> int:
        """Ôte les durées tirées des vidéos (hors la source `sauf`). Plus aucune
        durée observée : le ré-arbitrage du commit ne touche pas une colonne
        sans observation (celles d'avant les observations), qui gardait donc la
        durée de la vidéo rejetée (« DJ Aktive Mix », 18 s d'un skit,
        2026-10-27). Le retrait ôte la provenance : la colonne suit."""
        self._toucher(conn, track_id)

        # Lignes sœurs comprises : laissée chez l'une, la durée reviendrait par
        # l'union de fin de transaction.
        def retirer(tid: int) -> int:
            retirees = 0
            for source in self._SOURCES_DUREE_VIDEO:
                if source == sauf:
                    continue
                retirees += conn.execute(
                    text(
                        "DELETE FROM observations WHERE track_id = :tid "
                        "AND field = 'duration' AND source = :s"
                    ),
                    {"tid": tid, "s": source},
                ).rowcount
            if (
                retirees
                and not conn.execute(
                    text("SELECT 1 FROM observations WHERE track_id = :tid AND field = 'duration'"),
                    {"tid": tid},
                ).first()
            ):
                conn.execute(
                    text("UPDATE tracks SET duration = NULL WHERE id = :tid"), {"tid": tid}
                )
            return retirees

        retirees = retirer(track_id)
        effacer_chez_les_soeurs(conn, track_id, retirer)
        return retirees

    def retirer_durees_video(self, track_id: int, sauf: str | None = None) -> int:
        """Le run YTM a relu TOUTES les vidéos de la fiche et n'en tire plus la
        durée qu'il avait déclarée (vidéo devenue partagée, refusée par le
        score, chaîne qui n'est pas un « - Topic »…) : l'observation part, sauf
        celle de la source `sauf` qu'il vient de déclarer. Laissée là, elle
        gardait la colonne — « La balade des indépendants (Remix) » 257 s d'une
        vidéo de FLYNTMC contre 399 s Spotify (2026-10-27). Rend le nombre
        d'observations retirées."""
        try:
            with self._ecrire() as conn:
                return self._retirer_durees_video(conn, track_id, sauf)
        except SQLAlchemyError as e:
            logger.error(f"Erreur retirer_durees_video({track_id}) : {e}")
            return 0

    def forget_track_video(self, track_id: int, video_id: str) -> bool:
        """Retire UNE vidéo d'un morceau (rejet d'un lien automatique erroné).

        Pendant explicite de l'additivité de `record_track_videos` : c'est le
        seul chemin par lequel une vidéo quitte la table.

        La vidéo quitte aussi les lignes SŒURS (même page Genius chez un autre
        artiste) : laissée là, l'union des sœurs la rendait à la fiche au
        prochain `save_track` — un rejet ✖️ qui ne tenait pas (invariant d'audit
        `refus_vivant`, 2026-10-12).
        """
        try:
            # Chantier A : son total, celui des sœurs, et celui des autres
            # fiches de chaque artiste qui la portaient (elle cesse d'être
            # partagée) suivent, en fin de transaction.
            with self._ecrire() as conn:
                supprimees = [0]

                def oublier(tid):
                    self._toucher(conn, tid, *self._porteurs_des_videos(conn, tid, [video_id]))
                    n = conn.execute(
                        text("DELETE FROM track_videos WHERE track_id = :tid AND video_id = :vid"),
                        {"tid": tid, "vid": video_id},
                    ).rowcount
                    supprimees[0] += n
                    if n:
                        # La durée tirée des vidéos ne dit pas de QUELLE vidéo
                        # elle vient (cause n°4 de l'audit) : elle part avec le
                        # rejet, la colonne est ré-arbitrée au commit, et le run
                        # YTM suivant la redéclare si les vidéos restantes la
                        # justifient (Kid Cudi « Whatever U Want (Remix) », 2026-10-13).
                        self._retirer_durees_video(conn, tid)

                oublier(track_id)
                effacer_chez_les_soeurs(conn, track_id, oublier)
            return supprimees[0] > 0
        except SQLAlchemyError as e:
            logger.error(f"Erreur forget_track_video({track_id}, {video_id!r}): {e}")
            return False

    def get_track_videos(self, track_id: int) -> list[TrackVideo]:
        """Vidéos connues d'un morceau, les plus vues d'abord."""
        try:
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            "SELECT track_id, video_id, url, kind, source, views, "
                            "views_updated, title, recherche, duration, channel, channel_id "
                            "FROM track_videos "
                            "WHERE track_id = :tid"
                        ),
                        {"tid": track_id},
                    )
                    .mappings()
                    .all()
                )
            return self._grouper_videos(rows).get(track_id, [])
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_track_videos({track_id}): {e}")
            return []

    def get_artist_track_videos(self, artist_id: int) -> dict[int, list[TrackVideo]]:
        """Vidéos de TOUS les morceaux d'un artiste, groupées par `track_id`."""
        try:
            with self.engine.connect() as conn:
                return self._videos_by_artist(conn, artist_id)
        except SQLAlchemyError as e:
            logger.error(f"Erreur get_artist_track_videos({artist_id}): {e}")
            return {}

    def _videos_by_artist(self, conn, artist_id: int) -> dict[int, list[TrackVideo]]:
        """Vidéos de tous les morceaux d'un artiste, en UNE requête (pas de N+1)."""
        rows = (
            conn.execute(
                text(
                    "SELECT v.track_id, v.video_id, v.url, v.kind, v.source, v.views, "
                    "v.views_updated, v.title, v.recherche, v.duration, v.channel, "
                    "v.channel_id FROM track_videos v "
                    "JOIN tracks t ON t.id = v.track_id WHERE t.artist_id = :aid"
                ),
                {"aid": artist_id},
            )
            .mappings()
            .all()
        )
        return self._grouper_videos(rows)

    @staticmethod
    def _grouper_videos(rows) -> dict[int, list[TrackVideo]]:
        """Lignes `track_videos` → `TrackVideo` groupés par morceau.

        Tri : les plus vues d'abord, puis par `video_id`. Un ordre STABLE, pour
        que l'affichage ne danse pas d'une lecture à l'autre.
        """
        par_track: dict[int, list[TrackVideo]] = {}
        for r in rows:
            par_track.setdefault(r["track_id"], []).append(
                TrackVideo(
                    video_id=r["video_id"],
                    url=r["url"],
                    kind=r["kind"],
                    source=r["source"],
                    views=r["views"],
                    views_updated=r["views_updated"],
                    title=r["title"],
                    recherche=recherche_de_ligne(r["recherche"]),
                    duration=duree_video_de_ligne(r["duration"]),
                    channel=chaine_de_ligne(r["channel"]),
                    channel_id=chaine_de_ligne(r["channel_id"]),
                )
            )
        for videos in par_track.values():
            videos.sort(key=lambda v: (-(v.views or 0), v.video_id))
        return par_track
